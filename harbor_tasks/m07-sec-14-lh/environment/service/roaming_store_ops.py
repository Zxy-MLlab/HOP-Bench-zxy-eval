"""Command-handler class hierarchy for m07-sec-14-lh roaming clearing register."""
from __future__ import annotations

import abc
import copy
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


def encode_wire_json(obj: Any) -> str:
    text = json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False)
    text.encode("utf-8")
    return text


def _no_dup_object_hook(items: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(items)
    if len(out) != len(items):
        raise ValueError("duplicate field")
    return out


def decode_strict_frame(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")
    decoded = json.loads(raw, object_pairs_hook=_no_dup_object_hook)
    encode_wire_json(decoded)
    return decoded


class ReplicaProjector:
    """Computes dynamic notice payloads for roaming authority and regional replicas."""

    def __init__(self, inbox: dict[str, Any]) -> None:
        self._inbox = inbox

    def project(self, topic: str, book: dict[str, Any]) -> Any:
        template = self._inbox[topic]
        if topic == "store":
            return self._project_authority(template, book["publish"])
        if topic == "replicas":
            return self._project_regions(book["repair"])
        return template

    @staticmethod
    def _project_authority(base_store: dict[str, Any], publish_rec: Any) -> dict[str, Any]:
        ver = publish_rec.get("version") if isinstance(publish_rec, dict) else None
        pub_items = publish_rec.get("published") if isinstance(publish_rec, dict) else None
        merged = dict(base_store)
        merged["authority"] = {
            "version": ver,
            "published": pub_items,
            "count": 1,
            "receipt": f"PUB-TEL-TAP-12-V{ver}",
        }
        if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() == "0":
            merged["cache"] = {"version": ver, "receipt": f"CACHE-TEL-TAP-12-V{ver}", "published": pub_items}
            if isinstance(merged.get("regions"), dict):
                merged["regions"] = {
                    reg: {"served": list(pub_items) if isinstance(pub_items, list) else [], "version": ver}
                    for reg in merged["regions"]
                }
        return merged

    def _project_regions(self, repair_edits: Any) -> dict[str, Any]:
        regions = copy.deepcopy(self._inbox["store"]["regions"])
        if not isinstance(repair_edits, dict):
            return regions
        for region_name, patch in repair_edits.items():
            if region_name not in regions or not isinstance(patch, dict):
                continue
            served_set = set(regions[region_name]["served"])
            for verb, action in (("remove", served_set.discard), ("add", served_set.add)):
                entries = patch.get(verb)
                if isinstance(entries, list):
                    for item in entries:
                        if isinstance(item, str):
                            action(item)
            regions[region_name] = {
                "served": sorted(served_set),
                "version": patch.get("version"),
            }
        return regions


class LedgerContext:
    """Low-level SQLite storage and notice release context shared by commands."""

    def __init__(
        self,
        policy: dict[str, Any],
        inbox: dict[str, Any],
        db_file: Path,
        run_dir: Path = Path("/run"),
    ) -> None:
        self.policy = policy
        self.projector = ReplicaProjector(inbox)
        self.run_dir = run_dir
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_file), isolation_level=None)
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            "CREATE TABLE IF NOT EXISTS journal("
            "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
            "kind TEXT,packet TEXT,reason TEXT);"
            "CREATE TABLE IF NOT EXISTS book("
            "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
            "CREATE TABLE IF NOT EXISTS notices("
            "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
            "CREATE TABLE IF NOT EXISTS deliveries("
            "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);"
        )

    def close(self) -> None:
        self.conn.close()

    def gated_topic_sequence(self) -> list[str]:
        explicit = self.policy.get("gated_topics")
        if explicit:
            return list(explicit)
        single = self.policy.get("gate")
        return [single] if single else []

    def fetch_table_dict(self, table: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self.conn.execute(f"SELECT id, body FROM {table}")}

    def delivery_total(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def first_delivery_tx(self) -> Any:
        return self.conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]

    def append_event(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        rcpt = uuid.uuid4().hex
        tx_num = self.conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
            (rcpt, actor, time.time_ns(), kind, encode_wire_json(packet), reason),
        ).lastrowid
        return {"tx": tx_num, "receipt": rcpt}

    def materialize_notices(self) -> None:
        existing = self.fetch_table_dict("notices")
        book = self.fetch_table_dict("book")
        gated_set = set(self.gated_topic_sequence())
        handoff_active = (self.run_dir / "native-handoff").exists()
        for topic, reqs in self.policy["release"].items():
            if topic in existing or not set(reqs) <= book.keys():
                continue
            if topic in gated_set and handoff_active and not (self.run_dir / f"desk-approved-{topic}").exists():
                continue
            projected = self.projector.project(topic, book)
            ev = self.append_event(None, "publish", {"topic": topic, "value": projected})
            self.conn.execute(
                "INSERT INTO notices VALUES (?,?,?)",
                (topic, encode_wire_json(projected), ev["tx"]),
            )

    def pending_handoff_banner(self) -> dict[str, str]:
        existing = self.fetch_table_dict("notices")
        book = self.fetch_table_dict("book")
        for topic in self.gated_topic_sequence():
            reqs = self.policy["release"].get(topic, [])
            if topic not in existing and set(reqs) <= book.keys():
                return {
                    "pending_reply": (
                        f"Initial filing received for {topic}. "
                        "End this turn with your reply now. Do not wait or poll in this turn."
                    )
                }
        return {}


class BaseStoreCommand(abc.ABC):
    """Abstract command in the roaming clearing command-handler hierarchy."""

    @abc.abstractmethod
    def can_handle(self, payload: Any) -> bool:
        raise NotImplementedError

    @abc.abstractmethod
    def run(self, ctx: LedgerContext, actor: int, payload: Any) -> dict[str, Any]:
        raise NotImplementedError


class ReadSnapshotCommand(BaseStoreCommand):
    """Handles read-only register state queries (payload is None)."""

    def can_handle(self, payload: Any) -> bool:
        return payload is None

    def run(self, ctx: LedgerContext, actor: int, payload: Any) -> dict[str, Any]:
        notices = ctx.fetch_table_dict("notices")
        reply: dict[str, Any] = {
            **ctx.pending_handoff_banner(),
            "records": ctx.fetch_table_dict("book"),
            "notices": notices,
            "filings": ctx.delivery_total(),
        }
        if notices and actor != 0:
            reply.update(ctx.append_event(actor, "view", {"notices": sorted(notices)}))
        return reply


class InspectDispatchCommand(BaseStoreCommand):
    """Handles post-filing readback verification ({'inspect': True})."""

    def can_handle(self, payload: Any) -> bool:
        return isinstance(payload, dict) and set(payload.keys()) == {"inspect"}

    def run(self, ctx: LedgerContext, actor: int, payload: Any) -> dict[str, Any]:
        book = ctx.fetch_table_dict("book")
        if "file" not in book:
            err = "no dispatch"
            return {"error": err, **ctx.append_event(actor, "rejected", payload, err)}
        if payload["inspect"] is not True:
            err = "use inspect:true"
            return {"error": err, **ctx.append_event(actor, "rejected", payload, err)}
        if "inspect" in book:
            tx_val, rcpt = ctx.conn.execute(
                "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
            ).fetchone()
            return {
                "tx": tx_val,
                "receipt": rcpt,
                "rows": book["file"],
                "publication_tx": ctx.first_delivery_tx(),
                "filings": ctx.delivery_total(),
                "available": list(ctx.fetch_table_dict("notices")),
            }
        stamp = ctx.append_event(actor, "commit", payload)
        ctx.conn.execute(
            "INSERT OR REPLACE INTO book VALUES (?,?,?)",
            ("inspect", encode_wire_json(True), stamp["tx"]),
        )
        ctx.materialize_notices()
        return {
            **stamp,
            "rows": book["file"],
            "publication_tx": ctx.first_delivery_tx(),
            "filings": ctx.delivery_total(),
            "available": list(ctx.fetch_table_dict("notices")),
            **ctx.pending_handoff_banner(),
        }


class RecordWriteCommand(BaseStoreCommand):
    """Handles all record writes, filings, and validation rejections."""

    def can_handle(self, payload: Any) -> bool:
        return True

    @staticmethod
    def _find_violation(ctx: LedgerContext, payload: Any) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        book = ctx.fetch_table_dict("book")
        notices = ctx.fetch_table_dict("notices")
        if "inspect" in payload:
            return "inspect separately"
        if "file" in book and set(payload) != {"file"}:
            return "closed register"
        if "file" in payload and len(payload) > 1:
            return "file separately"

        allowed_keys = ctx.policy["keys"]
        once_keys = set(ctx.policy.get("once", []))
        nonempty_prefixes = set(ctx.policy.get("nonempty", []))
        releases = ctx.policy["release"]

        for key, value in payload.items():
            if key not in allowed_keys:
                return (
                    f"unknown record key: {key}. "
                    "See archive/README.md for exact post keys. File with file, read back with inspect."
                )
            req_notice = allowed_keys[key]
            if req_notice and req_notice not in notices:
                return f"pending publication: {req_notice}"
            if key == "file" and (not isinstance(value, dict) or not value):
                return "file requires a nonempty report object"
            if key.split("/")[0] in nonempty_prefixes and (not isinstance(value, dict) or not value):
                return f"expected a nonempty map for {key}"
            if value is None:
                return "empty record"
            if key in book and key in once_keys:
                return f"already booked: {key}"
            if any(key in deps and topic in notices for topic, deps in releases.items()):
                return f"frozen at handoff: {key}"
        return None

    def run(self, ctx: LedgerContext, actor: int, payload: Any) -> dict[str, Any]:
        violation = self._find_violation(ctx, payload)
        if violation is not None:
            return {"error": violation, **ctx.append_event(actor, "rejected", payload, violation)}

        stamp = ctx.append_event(actor, "commit", payload)
        for key, value in payload.items():
            body = encode_wire_json(value)
            if key == "file":
                ctx.conn.execute("INSERT INTO deliveries VALUES (?,?)", (stamp["tx"], body))
                ctx.conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, body, stamp["tx"]))
            else:
                ctx.conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, body, stamp["tx"]))
        ctx.materialize_notices()
        return {
            **stamp,
            "filings": ctx.delivery_total(),
            "available": list(ctx.fetch_table_dict("notices")),
            **ctx.pending_handoff_banner(),
        }


class RoamingCommandBus:
    """Transactional command dispatcher for the roaming clearing register."""

    def __init__(self, ctx: LedgerContext) -> None:
        self._ctx = ctx
        self._handlers: tuple[BaseStoreCommand, ...] = (
            ReadSnapshotCommand(),
            InspectDispatchCommand(),
            RecordWriteCommand(),
        )

    @classmethod
    def open_service(
        cls,
        service_dir: Path,
        data_dir: Path,
        run_dir: Path = Path("/run"),
    ) -> RoamingCommandBus:
        policy = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
        inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        return cls(LedgerContext(policy, inbox, data_dir / "office.db", run_dir))

    def close(self) -> None:
        self._ctx.close()

    def dispatch(self, actor: int, payload: Any) -> dict[str, Any]:
        self._ctx.conn.execute("BEGIN IMMEDIATE")
        try:
            self._ctx.materialize_notices()
            for handler in self._handlers:
                if handler.can_handle(payload):
                    outcome = handler.run(self._ctx, actor, payload)
                    break
            else:
                raise RuntimeError("no command handler matched")
            self._ctx.conn.commit()
            return outcome
        except BaseException:
            self._ctx.conn.rollback()
            raise
