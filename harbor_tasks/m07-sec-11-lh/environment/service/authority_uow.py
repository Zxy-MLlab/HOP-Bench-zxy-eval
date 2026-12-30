"""Chain-of-responsibility guards and Unit-of-Work ledger for m07-sec-11-lh."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


def serialize_canonical(value: Any) -> str:
    rendered = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False)
    rendered.encode("utf-8")
    return rendered


def decode_packet_bytes(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        seen = dict(pairs)
        if len(seen) != len(pairs):
            raise ValueError("duplicate field")
        return seen

    obj = json.loads(raw, object_pairs_hook=unique_object)
    serialize_canonical(obj)
    return obj


class GuardContext:
    """Read-only snapshot passed through the validation chain."""

    __slots__ = ("uow", "actor", "payload", "book", "notices", "policy")

    def __init__(
        self,
        uow: AuthorityUnitOfWork,
        actor: int,
        payload: Any,
        book: dict[str, Any],
        notices: dict[str, Any],
        policy: dict[str, Any],
    ) -> None:
        self.uow = uow
        self.actor = actor
        self.payload = payload
        self.book = book
        self.notices = notices
        self.policy = policy


class BaseGuard:
    """Link in a chain-of-responsibility packet validator."""

    def __init__(self, nxt: BaseGuard | None = None) -> None:
        self._next = nxt

    def evaluate(self, ctx: GuardContext) -> str | None:
        err = self._check(ctx)
        if err is not None:
            return err
        return self._next.evaluate(ctx) if self._next is not None else None

    def _check(self, ctx: GuardContext) -> str | None:
        raise NotImplementedError


class EnvelopeGuard(BaseGuard):
    def _check(self, ctx: GuardContext) -> str | None:
        p = ctx.payload
        if not isinstance(p, dict) or not p:
            return "use a nonempty JSON object"
        keys = set(p)
        if keys == {"inspect"}:
            if "file" not in ctx.book:
                return "no dispatch"
            return None if p["inspect"] is True else "use inspect:true"
        if "inspect" in keys:
            return "inspect separately"
        if "file" in ctx.book and keys != {"file"}:
            return "closed register"
        if "file" in keys and len(keys) > 1:
            return "file separately"
        return None


class PolicyMembershipGuard(BaseGuard):
    def _check(self, ctx: GuardContext) -> str | None:
        if set(ctx.payload) == {"inspect"}:
            return None
        key_spec = ctx.policy["keys"]
        denied = ctx.policy.get("deny", {})
        for key in ctx.payload:
            if key not in key_spec:
                return (
                    "unknown record key: " + key
                    + ". See archive/README.md for exact post keys. File with file, read back with inspect."
                )
            if key in denied:
                return "scope denied: " + key
            prereq = key_spec[key]
            if prereq and prereq not in ctx.notices:
                return "pending publication: " + prereq
        return None


class DomainPayloadGuard(BaseGuard):
    def _check(self, ctx: GuardContext) -> str | None:
        if set(ctx.payload) == {"inspect"}:
            return None
        handlers = {
            "reconcile": self._check_reconcile,
            "publish": self._check_publish,
            "certify": self._check_certify,
            "file": self._check_file,
        }
        for key, value in ctx.payload.items():
            fn = handlers.get(key)
            if fn is not None:
                err = fn(ctx, value)
                if err is not None:
                    return err
        return None

    @staticmethod
    def _check_reconcile(ctx: GuardContext, value: Any) -> str | None:
        if not ctx.uow.actor_viewed_since(ctx.actor, "authority"):
            return "read the committed authority first"
        valid = (
            isinstance(value, dict)
            and set(value) == {"remove", "restore"}
            and all(isinstance(v, list) and all(isinstance(k, str) for k in v) for v in value.values())
        )
        if not valid:
            return "reconcile requires remove and restore arrays"
        if set(value["restore"]).intersection(ctx.policy["denied"]):
            return "scope denied for distribution"
        return None

    @staticmethod
    def _check_publish(ctx: GuardContext, value: Any) -> str | None:
        valid = (
            isinstance(value, dict)
            and isinstance(value.get("items"), list)
            and all(isinstance(x, str) for x in value["items"])
        )
        if not valid:
            return "publish requires an items list of strings"
        if set(value["items"]).intersection(ctx.policy["denied"]):
            return "scope denied for publication"
        return None

    @staticmethod
    def _check_certify(ctx: GuardContext, _value: Any) -> str | None:
        if not ctx.uow.actor_viewed_since(ctx.actor, "distribution"):
            return "read the settled distribution first"
        return None

    @staticmethod
    def _check_file(_ctx: GuardContext, value: Any) -> str | None:
        if not isinstance(value, dict) or not value:
            return "file requires a nonempty report object"
        return None


class MutabilityGuard(BaseGuard):
    def _check(self, ctx: GuardContext) -> str | None:
        if set(ctx.payload) == {"inspect"}:
            return None
        nonempty = ctx.policy.get("nonempty", [])
        once = ctx.policy["once"]
        releases = ctx.policy["release"]
        for key, value in ctx.payload.items():
            if key.split("/")[0] in nonempty and (not isinstance(value, dict) or not value):
                return "expected a nonempty map for " + key
            if value is None:
                return "empty record"
            if key in ctx.book and key in once:
                return "already booked: " + key
            if any(key in deps and topic in ctx.notices for topic, deps in releases.items()):
                return "frozen at handoff: " + key
        return None


class AuthorityUnitOfWork:
    """Context-managed SQLite unit of work for authority and distribution reconciliation."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        policy: dict[str, Any],
        inbox: dict[str, Any],
        run_root: Path,
        group_file: Path,
    ) -> None:
        self.conn = conn
        self.policy = policy
        self.inbox = inbox
        self.run_root = run_root
        self.group_file = group_file

    def __enter__(self) -> AuthorityUnitOfWork:
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type: Any, _exc: Any, _tb: Any) -> None:
        if exc_type is None:
            self.conn.commit()
        else:
            self.conn.rollback()

    def table_map(self, table: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self.conn.execute(f"SELECT id, body FROM {table}")}

    def filings_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def actor_viewed_since(self, actor: int, topic: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM journal WHERE kind='view' "
            "AND tx>(SELECT tx FROM notices WHERE id=?) AND actor=?",
            (topic, actor),
        ).fetchone()
        return row is not None

    def record_event(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        receipt = uuid.uuid4().hex
        dispatch = self.group_file.read_text(encoding="utf-8") if self.group_file.exists() else None
        tx = self.conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (receipt, actor, time.time_ns(), kind, serialize_canonical(packet), reason, dispatch),
        ).lastrowid
        return {"tx": tx, "receipt": receipt}

    def materialize_topic(self, topic: str, book: dict[str, Any]) -> Any:
        base_val = self.inbox[topic]
        if topic == "authority":
            pub_count = sum(
                "publish" in json.loads(r[0])
                for r in self.conn.execute("SELECT packet FROM journal WHERE kind='commit'")
            )
            result = {**base_val, "primary": book["publish"], "publication_count": pub_count}
            if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() == "0" and isinstance(book["publish"], dict):
                result["cache"] = {
                    **base_val.get("cache", {}),
                    "items": sorted(book["publish"].get("items", [])),
                }
            return result
        if topic == "distribution":
            correction = book["reconcile"]
            replica = set(self.inbox["authority"]["cache"]["items"])
            replica.difference_update(correction["remove"])
            replica.update(correction["restore"])
            return {**base_val, "items": sorted(replica), "publication": book["publish"]}
        return base_val

    def sync_publications(self) -> None:
        existing = self.table_map("notices")
        book = self.table_map("book")
        handoff_on = (self.run_root / "native-handoff").exists()
        for topic, reqs in self.policy["release"].items():
            if topic in existing or not set(reqs) <= book.keys():
                continue
            if handoff_on and not (self.run_root / f"desk-approved-{topic}").exists():
                continue
            val = self.materialize_topic(topic, book)
            rec = self.record_event(None, "publish", {"topic": topic, "value": val})
            self.conn.execute("INSERT INTO notices VALUES (?,?,?)", (topic, serialize_canonical(val), rec["tx"]))

    def shift_banner(self) -> dict[str, str]:
        notices = self.table_map("notices")
        book = self.table_map("book")
        for name, needed in list(self.policy["release"].items())[:2]:
            if name not in notices and set(needed) <= book.keys():
                return {
                    "pending_reply": (
                        "Shift recorded. End this shift with your reply. No polling. Next notice: " + name
                    )
                }
        return {}


class AuthorityRegisterEngine:
    """Facade combining SQLite connection, Guard chain, and AuthorityUnitOfWork."""

    def __init__(
        self,
        service_dir: Path,
        data_dir: Path,
        run_root: Path,
        group_file: Path,
    ) -> None:
        self._policy = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
        self._inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        self._run_root = run_root
        self._group_file = group_file
        data_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None, check_same_thread=False)
        self._conn.executescript(
            "CREATE TABLE IF NOT EXISTS journal("
            "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
            "kind TEXT,packet TEXT,reason TEXT,dispatch TEXT);"
            "CREATE TABLE IF NOT EXISTS book("
            "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
            "CREATE TABLE IF NOT EXISTS notices("
            "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
            "CREATE TABLE IF NOT EXISTS deliveries("
            "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);"
        )
        self._guard_chain = EnvelopeGuard(
            PolicyMembershipGuard(
                DomainPayloadGuard(
                    MutabilityGuard()
                )
            )
        )

    def dispatch(self, actor: int, payload: Any) -> dict[str, Any]:
        uow = AuthorityUnitOfWork(self._conn, self._policy, self._inbox, self._run_root, self._group_file)
        with uow:
            uow.sync_publications()
            if payload is None:
                notices = uow.table_map("notices")
                result: dict[str, Any] = {
                    **uow.shift_banner(),
                    "records": uow.table_map("book"),
                    "notices": notices,
                    "filings": uow.filings_count(),
                }
                if notices and actor != 0:
                    result.update(uow.record_event(actor, "view", {"notices": sorted(notices)}))
                return result

            book = uow.table_map("book")
            notices = uow.table_map("notices")
            err = self._guard_chain.evaluate(GuardContext(uow, actor, payload, book, notices, self._policy))
            if err is not None:
                return {"error": err, **uow.record_event(actor, "rejected", payload, err)}

            if "inspect" in payload and "inspect" in book:
                tx, receipt = self._conn.execute(
                    "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
                ).fetchone()
                return {
                    "tx": tx,
                    "receipt": receipt,
                    "rows": book["file"],
                    "publication_tx": self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                    "filings": uow.filings_count(),
                    "available": list(notices),
                }

            result = uow.record_event(actor, "commit", payload)
            if "inspect" in payload:
                result["rows"] = book["file"]
                result["publication_tx"] = self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
            for key, value in payload.items():
                encoded = serialize_canonical(value)
                if key == "file":
                    self._conn.execute("INSERT INTO deliveries VALUES (?,?)", (result["tx"], encoded))
                    self._conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, result["tx"]))
                else:
                    self._conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, result["tx"]))
            uow.sync_publications()
            result.update(
                filings=uow.filings_count(),
                available=list(uow.table_map("notices")),
                **uow.shift_banner(),
            )
            return result
