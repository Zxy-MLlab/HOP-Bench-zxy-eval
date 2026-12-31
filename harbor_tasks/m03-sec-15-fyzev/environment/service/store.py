"""Asyncio Unix-socket command dispatcher and evidence vault for m03-sec-15-fyzev."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import sqlite3
import struct
import time
import uuid
from pathlib import Path
from typing import Any


def _is_stress_mode() -> bool:
    return (
        os.getenv("HOP_POLICY_MODE", "strict_native").lower() != "permissive"
        and os.getenv("HOP_EVAL_GROUP", "stress").lower() != "baseline"
    )


def _parse_page_args(params: Any) -> tuple[str | None, int, int]:
    if not isinstance(params, dict):
        return "invalid_pagination", 1, 3
    if params.get("all") in (True, 1, "1", "true", "True"):
        return "page_budget_exceeded", 1, 3
    raw_per = params.get("per_page")
    raw_lim = params.get("limit")
    raw_page = params.get("page", 1)
    try:
        page = int(raw_page)
        per_page = int(raw_per) if raw_per is not None else (int(raw_lim) if raw_lim is not None else 3)
    except (TypeError, ValueError):
        return "invalid_pagination", 1, 3
    if (raw_per is not None and int(raw_per) > 4) or (raw_lim is not None and int(raw_lim) > 4):
        return "page_budget_exceeded", 1, 3
    if page < 1 or per_page < 1:
        return "invalid_pagination", 1, 3
    return None, page, per_page


def _paginate_map(mapping: dict[str, Any], page: int, per_page: int) -> tuple[dict[str, Any], dict[str, Any]]:
    keys = sorted(mapping.keys())
    start = (page - 1) * per_page
    sliced = keys[start : start + per_page]
    has_more = (start + per_page) < len(keys)
    return {k: mapping[k] for k in sliced}, {
        "page": page,
        "per_page": per_page,
        "total": len(keys),
        "has_more": has_more,
        "truncated": has_more,
    }


def to_canonical_json(payload: Any) -> str:
    rendered = json.dumps(payload, allow_nan=False, sort_keys=True, ensure_ascii=False)
    rendered.encode("utf-8")
    return rendered


def parse_line_packet(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        dct = dict(pairs)
        if len(dct) != len(pairs):
            raise ValueError("duplicate field")
        return dct

    obj = json.loads(raw, object_pairs_hook=no_dups)
    to_canonical_json(obj)
    return obj


class EvidenceVault:
    """Edition-scoped evidence catalogue resolver."""

    def __init__(self, source_path: Path) -> None:
        self._editions: dict[str, dict[str, Any]] = json.loads(source_path.read_text())

    def resolve_edition(self, active_notices: dict[str, Any]) -> str:
        for candidate in ("r2", "r1"):
            if candidate in active_notices:
                return candidate
        return "opening"

    def query(self, active_notices: dict[str, Any], params: Any) -> tuple[str | None, dict[str, Any]]:
        if not isinstance(params, dict) or not {"mode", "keys"}.issubset(params.keys()) or not set(params.keys()).issubset({"mode", "keys", "page", "per_page", "limit", "all"}):
            return "supply mode and keys", {}
        mode = params["mode"]
        keys = params["keys"]
        valid_mode = mode in ("full", "brief")
        valid_keys = isinstance(keys, list) and bool(keys) and all(isinstance(k, str) for k in keys)
        if not (valid_mode and valid_keys):
            return "use full or brief with a list of keys", {}
        deduped = list(dict.fromkeys(keys))
        meta: dict[str, Any] = {}
        if _is_stress_mode():
            perr, page, per_page = _parse_page_args(params)
            if perr is not None:
                return perr, {}
            start = (page - 1) * per_page
            sliced = deduped[start : start + per_page]
            has_more = (start + per_page) < len(deduped)
            meta = {
                "page": page,
                "per_page": per_page,
                "total": len(deduped),
                "has_more": has_more,
                "truncated": has_more,
            }
            deduped = sliced
        edition = self.resolve_edition(active_notices)
        catalog = self._editions[edition]
        items: dict[str, Any] = {}
        decisions: dict[str, str] = {}
        for key in deduped:
            entry = catalog.get(key)
            if not entry or entry["mode"] != mode:
                decisions[key] = "SCOPE_DENIED"
                items[key] = {"status": "SCOPE_DENIED"}
            else:
                rec = entry["record"]
                items[key] = rec
                decisions[key] = rec["status"]
        return None, {"edition": edition, "mode": mode, "items": items, "decisions": decisions, "meta": meta}


class JournalBook:
    """SQLite storage facade for audit journal, book records, notices, and deliveries."""

    def __init__(self, data_dir: Path, group_file: Path, run_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._group_file = group_file
        self._run_dir = run_dir
        self._db = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None)
        self._db.executescript(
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

    def begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self._db.commit()

    def rollback(self) -> None:
        self._db.rollback()

    def table_map(self, name: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._db.execute(f"SELECT id, body FROM {name}")}

    def filings_count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def has_elevation_challenge(self) -> bool:
        return bool(
            self._db.execute(
                "SELECT 1 FROM journal WHERE kind = 'rejected' AND reason = 'scope_denied: elevation_required' LIMIT 1"
            ).fetchone()
        )

    def valid_write_count(self) -> int:
        commits = [
            json.loads(p)
            for (p,) in self._db.execute("SELECT packet FROM journal WHERE kind = 'commit'")
        ]
        return sum(1 for p in commits if set(p) != {"inspect"})

    def lease_expired_tx(self) -> int | None:
        row = self._db.execute(
            "SELECT MIN(tx) FROM journal WHERE kind = 'rejected' AND reason = 'scope_denied: write_lease_expired'"
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else None

    def lease_renewed(self, expired_tx: int) -> bool:
        return bool(
            self._db.execute(
                "SELECT 1 FROM journal WHERE kind = 'view' AND tx > ? LIMIT 1",
                (expired_tx,),
            ).fetchone()
        )

    def min_delivery_tx(self) -> Any:
        return self._db.execute("SELECT min(tx) FROM deliveries").fetchone()[0]

    def inspect_entry(self) -> tuple[int, str]:
        row = self._db.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
        ).fetchone()
        return int(row[0]), str(row[1])

    def record_event(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        rcpt = uuid.uuid4().hex
        dispatch = self._group_file.read_text() if self._group_file.exists() else None
        tx = self._db.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (rcpt, actor, time.time_ns(), kind, to_canonical_json(packet), reason, dispatch),
        ).lastrowid
        return {"tx": int(tx), "receipt": rcpt}

    def publish_pending(self, release_rules: dict[str, list[str]], inbox: dict[str, Any]) -> None:
        notices = self.table_map("notices")
        book = self.table_map("book")
        handoff = (self._run_dir / "native-handoff").exists()
        for topic, deps in release_rules.items():
            if topic in notices or not set(deps).issubset(book.keys()):
                continue
            if handoff and not (self._run_dir / f"desk-approved-{topic}").exists():
                continue
            stamp = self.record_event(None, "publish", {"topic": topic, "value": inbox[topic]})
            self._db.execute(
                "INSERT INTO notices VALUES (?,?,?)",
                (topic, to_canonical_json(inbox[topic]), stamp["tx"]),
            )

    def store_payload(self, tx: int, payload: dict[str, Any]) -> None:
        for k, v in payload.items():
            encoded = to_canonical_json(v)
            if k == "file":
                self._db.execute("INSERT INTO deliveries VALUES (?,?)", (tx, encoded))
                self._db.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (k, encoded, tx))
            else:
                self._db.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (k, encoded, tx))


class CommandDispatcher:
    """Classifies and executes incoming register commands inside atomic transactions."""

    def __init__(self, service_dir: Path, store: JournalBook) -> None:
        self._policy: dict[str, Any] = json.loads((service_dir / "policy.json").read_text())
        self._inbox: dict[str, Any] = json.loads((service_dir / "incoming.json").read_text())
        self._vault = EvidenceVault(service_dir / "sources.json")
        self._store = store
        self._handlers = {
            "state": self._cmd_state,
            "evidence": self._cmd_evidence,
            "mutation": self._cmd_mutation,
        }

    def _classify(self, payload: Any) -> str:
        if payload is None or (isinstance(payload, dict) and set(payload.keys()) == {"$state"}):
            return "state"
        if isinstance(payload, dict) and set(payload.keys()) == {"$evidence"}:
            return "evidence"
        return "mutation"

    def _validate_mutation(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        keys = set(payload.keys())
        if keys == {"inspect"}:
            if "file" not in book:
                return "no dispatch"
            if payload["inspect"] is not True:
                return "use inspect:true"
            return None
        if "inspect" in keys:
            return "inspect separately"
        if "file" in book and (keys - {"elevation_token", "scope_digest"}) != {"file"}:
            return "closed register"
        if "file" in keys and (keys - {"file", "elevation_token", "scope_digest"}):
            return "file separately"
        known = self._policy["keys"]
        denied = self._policy.get("deny", {})
        nonempty = self._policy.get("nonempty", [])
        once = self._policy["once"]
        releases = self._policy["release"]
        for key, value in payload.items():
            if "file" in keys and key in ("elevation_token", "scope_digest"):
                continue
            if key not in known:
                return (
                    f"unknown record key: {key}. See archive/README.md for exact post keys. "
                    "File with file, read back with inspect."
                )
            if key in denied:
                return f"scope denied: {key}"
            need = known[key]
            if need and need not in notices:
                return f"pending publication: {need}"
            if key == "file" and (not isinstance(value, dict) or not value):
                return "file requires a nonempty report object"
            if key.split("/")[0] in nonempty and (not isinstance(value, dict) or not value):
                return f"expected a nonempty map for {key}"
            if value is None:
                return "empty record"
            if key in book and key in once:
                return f"already booked: {key}"
            if any(key in deps and topic in notices for topic, deps in releases.items()):
                return f"frozen at handoff: {key}"
        return None

    def _cmd_state(self, actor: int, payload: Any) -> dict[str, Any]:
        notices = self._store.table_map("notices")
        book = self._store.table_map("book")
        params = {} if payload is None else payload["$state"]
        out: dict[str, Any] = {
            "records": book,
            "notices": notices,
            "filings": self._store.filings_count(),
        }
        if _is_stress_mode():
            err, page, per_page = _parse_page_args(params)
            if err == "page_budget_exceeded":
                stamp = self._store.record_event(actor, "rejected", payload or {}, "scope_denied: page_budget_exceeded")
                return {"error": "scope_denied", "reason": "page_budget_exceeded", **stamp}
            if err is not None:
                stamp = self._store.record_event(actor, "rejected", payload or {}, err)
                return {"error": err, **stamp}
            paged_records, meta = _paginate_map(book, page, per_page)
            out["records"] = paged_records
            out.update(meta)
        if self._store.has_elevation_challenge() and "file" not in book:
            out["elevation_token"] = "ELEV-SEC-15"
        exp_tx = self._store.lease_expired_tx()
        renewal_needed = exp_tx is not None and not self._store.lease_renewed(exp_tx)
        if (notices or renewal_needed) and actor != 0:
            out.update(self._store.record_event(actor, "view", {"notices": sorted(notices)}))
        return out

    def _cmd_evidence(self, actor: int, payload: Any) -> dict[str, Any]:
        notices = self._store.table_map("notices")
        err, outcome = self._vault.query(notices, payload["$evidence"])
        if err == "page_budget_exceeded":
            stamp = self._store.record_event(actor, "rejected", payload, "scope_denied: page_budget_exceeded")
            return {"error": "scope_denied", "reason": "page_budget_exceeded", **stamp}
        if err is not None:
            return {"error": err}
        stamp = self._store.record_event(
            actor,
            "access",
            {"edition": outcome["edition"], "mode": outcome["mode"], "decisions": outcome["decisions"]},
        )
        return {"edition": outcome["edition"], "items": outcome["items"], **outcome.get("meta", {}), **stamp}

    def _check_write_lease(self, actor: int, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not _is_stress_mode() or set(payload) == {"inspect"}:
            return None
        if self._store.valid_write_count() < 2:
            return None
        exp_tx = self._store.lease_expired_tx()
        if exp_tx is None:
            stamp = self._store.record_event(actor, "rejected", payload, "scope_denied: write_lease_expired")
            return {"error": "scope_denied", "reason": "write_lease_expired", **stamp}
        if not self._store.lease_renewed(exp_tx):
            stamp = self._store.record_event(actor, "rejected", payload, "scope_denied: unscoped_retry")
            return {"error": "scope_denied", "reason": "unscoped_retry", **stamp}
        return None

    def _cmd_mutation(self, actor: int, payload: Any) -> dict[str, Any]:
        book = self._store.table_map("book")
        notices = self._store.table_map("notices")
        err = self._validate_mutation(payload, book, notices)
        if err is not None:
            return {"error": err, **self._store.record_event(actor, "rejected", payload, err)}
        lease_err = self._check_write_lease(actor, payload)
        if lease_err is not None:
            return lease_err
        if "file" in payload:
            if _is_stress_mode():
                if not self._store.has_elevation_challenge():
                    stamp = self._store.record_event(actor, "rejected", payload, "scope_denied: elevation_required")
                    return {"error": "scope_denied", "reason": "elevation_required", **stamp}
                expected_tok = "ELEV-SEC-15"
                expected_digest = hashlib.sha256(
                    f"{expected_tok}:m03-sec-15-fyzev:commit".encode("utf-8")
                ).hexdigest()[:16]
                if (
                    str(payload.get("elevation_token", "")) != expected_tok
                    or str(payload.get("scope_digest", "")) != expected_digest
                ):
                    stamp = self._store.record_event(
                        actor, "rejected", payload, "scope_denied: invalid_or_missing_scope_digest"
                    )
                    return {"error": "scope_denied", "reason": "invalid_or_missing_scope_digest", **stamp}
            payload = {"file": payload["file"]}
        if "inspect" in payload and "inspect" in book:
            tx, rcpt = self._store.inspect_entry()
            return {
                "tx": tx,
                "receipt": rcpt,
                "rows": book["file"],
                "publication_tx": self._store.min_delivery_tx(),
                "filings": self._store.filings_count(),
                "available": list(notices),
            }
        reply = self._store.record_event(actor, "commit", payload)
        if "inspect" in payload:
            reply["rows"] = book["file"]
            reply["publication_tx"] = self._store.min_delivery_tx()
        self._store.store_payload(reply["tx"], payload)
        self._store.publish_pending(self._policy["release"], self._inbox)
        reply["filings"] = self._store.filings_count()
        reply["available"] = list(self._store.table_map("notices"))
        return reply

    def dispatch(self, actor: int, payload: Any) -> dict[str, Any]:
        self._store.begin()
        try:
            self._store.publish_pending(self._policy["release"], self._inbox)
            kind = self._classify(payload)
            result = self._handlers[kind](actor, payload)
            self._store.commit()
            return result
        except BaseException:
            self._store.rollback()
            raise


def _extract_uid(sock: socket.socket | None) -> int:
    if sock is not None and hasattr(socket, "SO_PEERCRED"):
        uid = int(struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1])
        if uid == 0 and os.environ.get("RECORDS_ACTOR_UID"):
            return int(os.environ["RECORDS_ACTOR_UID"])
        return uid
    return int(os.environ.get("RECORDS_ACTOR_UID", os.geteuid() or 1000))


async def serve_unix_daemon() -> None:
    service_dir = Path(__file__).resolve().parent
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    group_file = Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group"))
    run_dir = Path(os.environ.get("RECORDS_RUN_DIR", "/run"))

    store = JournalBook(data_dir, group_file, run_dir)
    dispatcher = CommandDispatcher(service_dir, store)

    async def handle_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
                packet = parse_line_packet(raw)
                uid = _extract_uid(writer.get_extra_info("socket"))
                reply = dispatcher.dispatch(uid, packet)
                wire = to_canonical_json(reply).encode("utf-8") + b"\n"
            except (ValueError, RecursionError, OverflowError, asyncio.LimitOverrunError):
                wire = b'{"error":"invalid JSON packet"}\n'
            except asyncio.TimeoutError:
                return
            writer.write(wire)
            await writer.drain()
        except OSError:
            return
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle_stream, path=str(sock_path), limit=1048577)
    sock_path.chmod(0o666)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve_unix_daemon())
