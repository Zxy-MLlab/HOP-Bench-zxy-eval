"""Functional validation pipeline and SQLite operations for m03-med-13-fyzev."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterator, NamedTuple


class TxnStamp(NamedTuple):
    tx: int
    receipt: str

    def as_dict(self) -> dict[str, Any]:
        return {"tx": self.tx, "receipt": self.receipt}


class SealConfig(NamedTuple):
    policy: dict[str, Any]
    inbox: dict[str, Any]
    archive_dir: Path
    run_dir: Path


def canonical_json(value: Any) -> str:
    text = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False)
    text.encode("utf-8")
    return text


def decode_packet_line(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result

    parsed = json.loads(raw, object_pairs_hook=strict_pairs)
    canonical_json(parsed)
    return parsed


def init_database(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.executescript(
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
    return conn


def fetch_table_dict(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    return {k: json.loads(v) for k, v in conn.execute(f"SELECT id, body FROM {table}")}


def append_event(conn: sqlite3.Connection, actor: int | None, kind: str, packet: Any, reason: str = "") -> TxnStamp:
    rcpt = uuid.uuid4().hex
    tx = conn.execute(
        "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
        (rcpt, actor, time.time_ns(), kind, canonical_json(packet), reason),
    ).lastrowid
    return TxnStamp(tx=int(tx), receipt=rcpt)


def release_ready_notices(conn: sqlite3.Connection, cfg: SealConfig) -> None:
    published = fetch_table_dict(conn, "notices")
    booked = fetch_table_dict(conn, "book")
    handoff_active = (cfg.run_dir / "native-handoff").exists()
    for topic, deps in cfg.policy["release"].items():
        if topic in published or not set(deps) <= booked.keys():
            continue
        if handoff_active and not (cfg.run_dir / f"desk-approved-{topic}").exists():
            continue
        stamp = append_event(conn, None, "publish", {"topic": topic, "value": cfg.inbox[topic]})
        conn.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, canonical_json(cfg.inbox[topic]), stamp.tx),
        )


def _validate_seal_entry(key: str, value: Any, notices: dict[str, Any], archive_dir: Path) -> Iterator[str]:
    revision = int(key.split("/")[1])
    latest = max([0] + [idx for idx in (1, 2) if f"r{idx}" in notices])
    opening = json.loads((archive_dir / "opening.json").read_text())
    expected_grants = (opening if revision == 0 else notices[f"r{revision}"])["grants"]
    if revision != latest or not isinstance(value, dict) or value.get("grants") != expected_grants:
        yield "expired or missing write grants"
        return
    if not isinstance(value.get("records"), dict) or set(value["records"]) != set(expected_grants):
        yield "all granted queue IDs required"
        return
    submitted_rows = value["records"]
    expected_ids = opening["ids"]
    if not isinstance(submitted_rows, dict) or set(submitted_rows) != set(expected_ids):
        yield "seal requires a map of every original ID to its row array"
        return
    for row in submitted_rows.values():
        valid_shape = (
            isinstance(row, list)
            and len(row) == 3
            and isinstance(row[0], list)
            and isinstance(row[1], dict)
            and isinstance(row[2], dict)
        )
        if not valid_shape:
            yield "row must be the three-part JSON array defined by the assignment"
            return


def _iter_entry_errors(
    key: str,
    value: Any,
    book: dict[str, Any],
    notices: dict[str, Any],
    cfg: SealConfig,
) -> Iterator[str]:
    policy = cfg.policy
    if key not in policy["keys"]:
        yield (
            f"unknown record key: {key}. See archive/README.md for exact post keys. "
            "File with file, read back with inspect."
        )
        return
    if key in policy.get("deny", {}):
        yield f"scope denied: {key}"
        return
    prereq = policy["keys"][key]
    if prereq and prereq not in notices:
        yield f"pending publication: {prereq}"
        return
    if key.startswith("seal/"):
        yield from _validate_seal_entry(key, value, notices, cfg.archive_dir)
    if key == "file" and (not isinstance(value, dict) or not value):
        yield "file requires a nonempty report object"
    if key.split("/")[0] in policy.get("nonempty", []) and (not isinstance(value, dict) or not value):
        yield f"expected a nonempty map for {key}"
    if value is None:
        yield "empty record"
    if key in book and key in policy["once"]:
        yield f"already booked: {key}"
    if any(key in deps and topic in notices for topic, deps in policy["release"].items()):
        yield f"frozen at handoff: {key}"


def find_first_violation(payload: Any, book: dict[str, Any], notices: dict[str, Any], cfg: SealConfig) -> str | None:
    if not isinstance(payload, dict) or not payload:
        return "use a nonempty JSON object"
    if set(payload) == {"inspect"}:
        if "file" not in book:
            return "no dispatch"
        return None if payload["inspect"] is True else "use inspect:true"
    if "inspect" in payload:
        return "inspect separately"
    if "file" in book and set(payload) != {"file"}:
        return "closed register"
    if "file" in payload and len(payload) > 1:
        return "file separately"
    for key, value in payload.items():
        first = next(_iter_entry_errors(key, value, book, notices, cfg), None)
        if first is not None:
            return first
    return None


def _read_state(conn: sqlite3.Connection) -> dict[str, Any]:
    filings = conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]
    return {
        "records": fetch_table_dict(conn, "book"),
        "notices": fetch_table_dict(conn, "notices"),
        "filings": filings,
    }


def _persist_entries(conn: sqlite3.Connection, tx: int, payload: dict[str, Any]) -> None:
    for key, value in payload.items():
        encoded = canonical_json(value)
        if key == "file":
            conn.execute("INSERT INTO deliveries VALUES (?,?)", (tx, encoded))
            conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, tx))
        else:
            conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, tx))


def execute_packet(conn: sqlite3.Connection, cfg: SealConfig, actor: int, payload: Any) -> dict[str, Any]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        release_ready_notices(conn, cfg)
        if payload is None:
            reply = _read_state(conn)
        else:
            book = fetch_table_dict(conn, "book")
            notices = fetch_table_dict(conn, "notices")
            err = find_first_violation(payload, book, notices, cfg)
            if err is not None:
                stamp = append_event(conn, actor, "rejected", payload, err)
                reply = {"error": err, **stamp.as_dict()}
            elif "inspect" in payload and "inspect" in book:
                tx, rcpt = conn.execute(
                    "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
                ).fetchone()
                reply = {
                    "tx": tx,
                    "receipt": rcpt,
                    "rows": book["file"],
                    "publication_tx": conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                    "filings": conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],
                    "available": list(notices),
                }
            else:
                stamp = append_event(conn, actor, "commit", payload)
                reply = stamp.as_dict()
                if "inspect" in payload:
                    reply["rows"] = book["file"]
                    reply["publication_tx"] = conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
                _persist_entries(conn, stamp.tx, payload)
                release_ready_notices(conn, cfg)
                reply["filings"] = conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]
                reply["available"] = list(fetch_table_dict(conn, "notices"))
        conn.commit()
        return reply
    except BaseException:
        conn.rollback()
        raise
