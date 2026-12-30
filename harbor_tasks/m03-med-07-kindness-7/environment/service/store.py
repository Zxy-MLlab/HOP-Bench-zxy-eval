"""Class-based state machine register for m03-med-07-kindness-7."""
from __future__ import annotations

import contextlib
import dataclasses
import enum
import json
import os
import socket
import sqlite3
import struct
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

FRAME_LIMIT = 1048576
CLIENT_TIMEOUT = 5.0


class RegisterPhase(enum.Enum):
    OPEN = "open"
    FILED = "filed"


@dataclasses.dataclass(frozen=True)
class RuntimePaths:
    service_dir: Path
    data_dir: Path
    socket_path: Path
    group_file: Path
    run_dir: Path

    @classmethod
    def from_environment(cls) -> RuntimePaths:
        return cls(
            service_dir=Path(__file__).resolve().parent,
            data_dir=Path(os.environ.get("RECORDS_DIR", "/var/lib/records")),
            socket_path=Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock")),
            group_file=Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group")),
            run_dir=Path(os.environ.get("RECORDS_RUN_DIR", "/run")),
        )


def serialize_canonical(obj: Any) -> str:
    encoded = json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False)
    encoded.encode("utf-8")
    return encoded


def decode_strict_frame(raw: bytes) -> Any:
    if len(raw) > FRAME_LIMIT or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise ValueError("duplicate field")
        return mapping

    parsed = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    serialize_canonical(parsed)
    return parsed


class LedgerDatabase:
    """SQLite persistence layer with explicit transactional context management."""

    SCHEMA_STATEMENTS = (
        "CREATE TABLE IF NOT EXISTS journal("
        "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
        "kind TEXT,packet TEXT,reason TEXT,dispatch TEXT)",
        "CREATE TABLE IF NOT EXISTS book("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx))",
        "CREATE TABLE IF NOT EXISTS notices("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx))",
        "CREATE TABLE IF NOT EXISTS deliveries("
        "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT)",
    )

    def __init__(self, db_file: Path, group_file: Path) -> None:
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self._group_file = group_file
        self._conn = sqlite3.connect(str(db_file), isolation_level=None)
        for ddl in self.SCHEMA_STATEMENTS:
            self._conn.execute(ddl)

    @contextlib.contextmanager
    def atomic(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def load_map(self, table_name: str) -> dict[str, Any]:
        cursor = self._conn.execute(f"SELECT id, body FROM {table_name}")
        return {row_id: json.loads(raw_body) for row_id, raw_body in cursor}

    def delivery_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()
        return int(row[0])

    def first_delivery_tx(self) -> Any:
        row = self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()
        return row[0]

    def inspect_metadata(self) -> tuple[int, str]:
        row = self._conn.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
        ).fetchone()
        return int(row[0]), str(row[1])

    def log_journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        token = uuid.uuid4().hex
        dispatch_note = self._group_file.read_text() if self._group_file.exists() else None
        cursor = self._conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (token, actor, time.time_ns(), kind, serialize_canonical(packet), reason, dispatch_note),
        )
        return {"tx": int(cursor.lastrowid), "receipt": token}

    def publish_notice(self, topic: str, body: Any, tx_id: int) -> None:
        self._conn.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, serialize_canonical(body), tx_id),
        )

    def apply_mutation(self, tx_id: int, entries: dict[str, Any]) -> None:
        for record_key, record_val in entries.items():
            encoded = serialize_canonical(record_val)
            if record_key == "file":
                self._conn.execute("INSERT INTO deliveries VALUES (?,?)", (tx_id, encoded))
                self._conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (record_key, encoded, tx_id))
            else:
                self._conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (record_key, encoded, tx_id))


class PolicyGuard:
    """Rule-table validator for incoming mutation packets."""

    def __init__(self, policy_doc: dict[str, Any]) -> None:
        self._keys: dict[str, Any] = policy_doc["keys"]
        self._release: dict[str, list[str]] = policy_doc["release"]
        self._once: set[str] = set(policy_doc["once"])
        self._deny: dict[str, Any] = policy_doc.get("deny", {})
        self._nonempty: set[str] = set(policy_doc.get("nonempty", []))
        self._entry_rules: tuple[Callable[[str, Any, dict[str, Any], dict[str, Any]], str | None], ...] = (
            self._check_known_key,
            self._check_denied,
            self._check_prerequisite,
            self._check_file_nonempty,
            self._check_map_nonempty,
            self._check_not_null,
            self._check_write_once,
            self._check_handoff_freeze,
        )

    def _check_known_key(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if k not in self._keys:
            return (
                f"unknown record key: {k}. See archive/README.md for exact post keys. "
                "File with file, read back with inspect."
            )
        return None

    def _check_denied(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        return f"scope denied: {k}" if k in self._deny else None

    def _check_prerequisite(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        prereq = self._keys[k]
        return f"pending publication: {prereq}" if prereq and prereq not in notices else None

    def _check_file_nonempty(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if k == "file" and (not isinstance(v, dict) or not v):
            return "file requires a nonempty report object"
        return None

    def _check_map_nonempty(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        prefix = k.split("/")[0]
        if prefix in self._nonempty and (not isinstance(v, dict) or not v):
            return f"expected a nonempty map for {k}"
        return None

    def _check_not_null(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        return "empty record" if v is None else None

    def _check_write_once(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        return f"already booked: {k}" if (k in book and k in self._once) else None

    def _check_handoff_freeze(self, k: str, v: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        frozen = any(k in deps and topic in notices for topic, deps in self._release.items())
        return f"frozen at handoff: {k}" if frozen else None

    def evaluate(self, payload: Any, phase: RegisterPhase, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        key_set = set(payload.keys())
        if key_set == {"inspect"}:
            if phase is not RegisterPhase.FILED:
                return "no dispatch"
            return None if payload["inspect"] is True else "use inspect:true"
        if "inspect" in key_set:
            return "inspect separately"
        if phase is RegisterPhase.FILED and key_set != {"file"}:
            return "closed register"
        if "file" in key_set and len(key_set) > 1:
            return "file separately"
        for key, value in payload.items():
            for rule in self._entry_rules:
                violation = rule(key, value, book, notices)
                if violation is not None:
                    return violation
        return None


class RegisterStateMachine:
    """Coordinates state queries, notice releases, and packet transitions."""

    def __init__(self, paths: RuntimePaths) -> None:
        policy_doc = json.loads((paths.service_dir / "policy.json").read_text())
        self._release_map: dict[str, list[str]] = policy_doc["release"]
        self._inbox: dict[str, Any] = json.loads((paths.service_dir / "incoming.json").read_text())
        self._run_dir = paths.run_dir
        self._db = LedgerDatabase(paths.data_dir / "office.db", paths.group_file)
        self._guard = PolicyGuard(policy_doc)

    def _current_phase(self, book: dict[str, Any]) -> RegisterPhase:
        return RegisterPhase.FILED if "file" in book else RegisterPhase.OPEN

    def _sync_notices(self) -> None:
        published = self._db.load_map("notices")
        book = self._db.load_map("book")
        gated = (self._run_dir / "native-handoff").exists()
        for topic, reqs in self._release_map.items():
            if topic in published or not set(reqs).issubset(book.keys()):
                continue
            if gated and not (self._run_dir / f"desk-approved-{topic}").exists():
                continue
            stamp = self._db.log_journal(None, "publish", {"topic": topic, "value": self._inbox[topic]})
            self._db.publish_notice(topic, self._inbox[topic], stamp["tx"])

    def _snapshot_state(self) -> dict[str, Any]:
        return {
            "records": self._db.load_map("book"),
            "notices": self._db.load_map("notices"),
            "filings": self._db.delivery_count(),
        }

    def _handle_state_query(self, actor: int) -> dict[str, Any]:
        reply = self._snapshot_state()
        if reply["notices"] and actor != 0:
            reply.update(self._db.log_journal(actor, "view", {"notices": sorted(reply["notices"])}))
        return reply

    def _handle_cached_inspect(self, book: dict[str, Any], notices: dict[str, Any]) -> dict[str, Any]:
        tx_id, receipt = self._db.inspect_metadata()
        return {
            "tx": tx_id,
            "receipt": receipt,
            "rows": book["file"],
            "publication_tx": self._db.first_delivery_tx(),
            "filings": self._db.delivery_count(),
            "available": list(notices),
        }

    def _handle_commit(self, actor: int, payload: dict[str, Any], book: dict[str, Any]) -> dict[str, Any]:
        reply = self._db.log_journal(actor, "commit", payload)
        if "inspect" in payload:
            reply["rows"] = book["file"]
            reply["publication_tx"] = self._db.first_delivery_tx()
        self._db.apply_mutation(reply["tx"], payload)
        self._sync_notices()
        reply["filings"] = self._db.delivery_count()
        reply["available"] = list(self._db.load_map("notices"))
        return reply

    def process(self, actor: int, payload: Any) -> dict[str, Any]:
        with self._db.atomic():
            self._sync_notices()
            if payload is None:
                return self._handle_state_query(actor)
            book = self._db.load_map("book")
            notices = self._db.load_map("notices")
            phase = self._current_phase(book)
            reason = self._guard.evaluate(payload, phase, book, notices)
            if reason is not None:
                return {"error": reason, **self._db.log_journal(actor, "rejected", payload, reason)}
            if "inspect" in payload and "inspect" in book:
                return self._handle_cached_inspect(book, notices)
            return self._handle_commit(actor, payload, book)


class UnixRegisterServer:
    """Direct AF_UNIX listener dispatching packets into RegisterStateMachine."""

    def __init__(self, paths: RuntimePaths) -> None:
        self._paths = paths
        self._machine = RegisterStateMachine(paths)

    @staticmethod
    def _resolve_peer_uid(conn: socket.socket) -> int:
        if hasattr(socket, "SO_PEERCRED"):
            raw_cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            uid = int(struct.unpack("3i", raw_cred)[1])
            if uid == 0 and os.environ.get("RECORDS_ACTOR_UID"):
                return int(os.environ["RECORDS_ACTOR_UID"])
            return uid
        return int(os.environ.get("RECORDS_ACTOR_UID", os.geteuid() or 1000))

    def _serve_connection(self, conn: socket.socket) -> None:
        conn.settimeout(CLIENT_TIMEOUT)
        try:
            with conn:
                with conn.makefile("rb") as stream:
                    frame = stream.readline(FRAME_LIMIT + 1)
                try:
                    packet = decode_strict_frame(frame)
                    actor = self._resolve_peer_uid(conn)
                    reply = self._machine.process(actor, packet)
                    wire = serialize_canonical(reply).encode("utf-8") + b"\n"
                except (ValueError, RecursionError, OverflowError):
                    wire = b'{"error":"invalid JSON packet"}\n'
                conn.sendall(wire)
        except OSError:
            return

    def run_forever(self) -> None:
        sock_path = self._paths.socket_path
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        sock_path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(sock_path))
            sock_path.chmod(0o666)
            listener.listen(64)
            while True:
                client, _ = listener.accept()
                self._serve_connection(client)


if __name__ == "__main__":
    UnixRegisterServer(RuntimePaths.from_environment()).run_forever()
