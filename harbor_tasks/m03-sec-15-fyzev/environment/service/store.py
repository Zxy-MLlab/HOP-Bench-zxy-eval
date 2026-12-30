"""Asyncio Unix-socket command dispatcher and evidence vault for m03-sec-15-fyzev."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import struct
import time
import uuid
from pathlib import Path
from typing import Any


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
        if not isinstance(params, dict) or set(params.keys()) != {"mode", "keys"}:
            return "supply mode and keys", {}
        mode = params["mode"]
        keys = params["keys"]
        valid_mode = mode in ("full", "brief")
        valid_keys = isinstance(keys, list) and bool(keys) and all(isinstance(k, str) for k in keys)
        if not (valid_mode and valid_keys):
            return "use full or brief with a list of keys", {}
        edition = self.resolve_edition(active_notices)
        catalog = self._editions[edition]
        items: dict[str, Any] = {}
        decisions: dict[str, str] = {}
        for key in dict.fromkeys(keys):
            entry = catalog.get(key)
            if not entry or entry["mode"] != mode:
                decisions[key] = "SCOPE_DENIED"
                items[key] = {"status": "SCOPE_DENIED"}
            else:
                rec = entry["record"]
                items[key] = rec
                decisions[key] = rec["status"]
        return None, {"edition": edition, "mode": mode, "items": items, "decisions": decisions}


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
        if payload is None:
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
        if "file" in book and keys != {"file"}:
            return "closed register"
        if "file" in keys and len(keys) > 1:
            return "file separately"
        known = self._policy["keys"]
        denied = self._policy.get("deny", {})
        nonempty = self._policy.get("nonempty", [])
        once = self._policy["once"]
        releases = self._policy["release"]
        for key, value in payload.items():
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
        out: dict[str, Any] = {
            "records": self._store.table_map("book"),
            "notices": notices,
            "filings": self._store.filings_count(),
        }
        if notices and actor != 0:
            out.update(self._store.record_event(actor, "view", {"notices": sorted(notices)}))
        return out

    def _cmd_evidence(self, actor: int, payload: Any) -> dict[str, Any]:
        notices = self._store.table_map("notices")
        err, outcome = self._vault.query(notices, payload["$evidence"])
        if err is not None:
            return {"error": err}
        stamp = self._store.record_event(
            actor,
            "access",
            {"edition": outcome["edition"], "mode": outcome["mode"], "decisions": outcome["decisions"]},
        )
        return {"edition": outcome["edition"], "items": outcome["items"], **stamp}

    def _cmd_mutation(self, actor: int, payload: Any) -> dict[str, Any]:
        book = self._store.table_map("book")
        notices = self._store.table_map("notices")
        err = self._validate_mutation(payload, book, notices)
        if err is not None:
            return {"error": err, **self._store.record_event(actor, "rejected", payload, err)}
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
