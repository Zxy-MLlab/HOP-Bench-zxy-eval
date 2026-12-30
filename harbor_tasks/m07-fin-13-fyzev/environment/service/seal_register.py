"""Generator-validated functional register for m07-fin-13-fyzev sealed audit records."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator


def dump_strict_json(payload: Any) -> str:
    rendered = json.dumps(payload, allow_nan=False, sort_keys=True, ensure_ascii=False)
    rendered.encode("utf-8")
    return rendered


def parse_line_packet(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def no_duplicates(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("duplicate field")
        return out

    obj = json.loads(raw, object_pairs_hook=no_duplicates)
    dump_strict_json(obj)
    return obj


def _iter_seal_errors(submitted_rows: Any, archive_dir: Path) -> Iterator[str]:
    opening = json.loads((archive_dir / "opening.json").read_text(encoding="utf-8"))
    ids = set(opening["ids"])
    if not isinstance(submitted_rows, dict) or set(submitted_rows) != ids:
        yield "seal requires a map of every original ID to its row array"
        return
    for row in submitted_rows.values():
        valid = (
            isinstance(row, list)
            and len(row) == 3
            and isinstance(row[0], dict)
            and isinstance(row[1], list)
            and isinstance(row[2], dict)
        )
        if not valid:
            yield "row must be the three-part JSON array defined by the assignment"
            return


def _iter_validation_errors(
    payload: Any,
    book: dict[str, Any],
    notices: dict[str, Any],
    policy: dict[str, Any],
    archive_dir: Path,
) -> Iterator[str]:
    if not isinstance(payload, dict) or not payload:
        yield "use a nonempty JSON object"
        return
    if set(payload) == {"inspect"}:
        if "file" not in book:
            yield "no dispatch"
        elif payload["inspect"] is not True:
            yield "use inspect:true"
        return
    if "inspect" in payload:
        yield "inspect separately"
        return
    if "file" in book and set(payload) != {"file"}:
        yield "closed register"
        return
    if "file" in payload and len(payload) > 1:
        yield "file separately"
        return

    key_map = policy["keys"]
    denied = policy.get("deny", {})
    nonempty_prefixes = policy.get("nonempty", [])
    once_keys = policy["once"]
    releases = policy["release"]

    for key, value in payload.items():
        if key not in key_map:
            yield (
                "unknown record key: " + key
                + ". See archive/README.md for exact post keys. File with file, read back with inspect."
            )
            return
        if key in denied:
            yield "scope denied: " + key
            return
        prereq = key_map[key]
        if prereq and prereq not in notices:
            yield "pending publication: " + prereq
            return
        if key.startswith("seal/"):
            yield from _iter_seal_errors(value, archive_dir)
        if key == "file" and (not isinstance(value, dict) or not value):
            yield "file requires a nonempty report object"
            return
        if key.split("/")[0] in nonempty_prefixes and (not isinstance(value, dict) or not value):
            yield "expected a nonempty map for " + key
            return
        if value is None:
            yield "empty record"
            return
        if key in book and key in once_keys:
            yield "already booked: " + key
            return
        if any(key in deps and topic in notices for topic, deps in releases.items()):
            yield "frozen at handoff: " + key
            return


def build_register_handler(
    service_dir: Path,
    data_dir: Path,
    run_root: Path,
    archive_dir: Path,
) -> Callable[[int, Any], dict[str, Any]]:
    policy = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
    inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None)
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

    @contextmanager
    def transaction() -> Iterator[None]:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def fetch_table(name: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in conn.execute(f"SELECT id, body FROM {name}")}

    def count_filings() -> int:
        return int(conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def log_event(actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        receipt = uuid.uuid4().hex
        tx_id = conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
            (receipt, actor, time.time_ns(), kind, dump_strict_json(packet), reason),
        ).lastrowid
        return {"tx": tx_id, "receipt": receipt}

    drift_on = os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0"
    show_diff = os.environ.get("HOP_COMPLETION_VERIFY_MODE") == "strict_with_diff_hint"

    def publish_pending() -> None:
        existing = fetch_table("notices")
        book = fetch_table("book")
        native_gate = (run_root / "native-handoff").exists()
        for topic, reqs in policy["release"].items():
            if topic in existing or not set(reqs) <= book.keys():
                continue
            if native_gate and topic == policy["gate"] and not (run_root / f"desk-approved-{topic}").exists():
                continue
            val = inbox[topic]
            if topic == "audit":
                pools = book["seal/2"]
                if not drift_on:
                    # Audit time is not a seal index. A synchronized receiver
                    # holds revision 2 for every pool, even those missing in stress.
                    val = {**val, "targets": [], "observations": [],
                           "replica_versions": dict.fromkeys(pools, 2)}
                elif show_diff:
                    val = {**val, "version_exceptions": sorted(
                        k for k in pools if val["replica_versions"].get(k) != 2)}
            rec = log_event(None, "publish", {"topic": topic, "value": val, "drift_enabled": drift_on})
            conn.execute(
                "INSERT INTO notices VALUES (?,?,?)",
                (topic, dump_strict_json(val), rec["tx"]),
            )

    def op_read(_actor: int, _payload: Any) -> dict[str, Any]:
        return {
            "records": fetch_table("book"),
            "notices": fetch_table("notices"),
            "filings": count_filings(),
        }

    def op_replay_inspect(_actor: int, _payload: Any) -> dict[str, Any]:
        tx, receipt = conn.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
        ).fetchone()
        return {
            "tx": tx,
            "receipt": receipt,
            "rows": fetch_table("book")["file"],
            "publication_tx": conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
            "filings": count_filings(),
            "available": list(fetch_table("notices")),
        }

    def op_commit(actor: int, payload: dict[str, Any]) -> dict[str, Any]:
        rec = log_event(actor, "commit", payload)
        if "inspect" in payload:
            rec["rows"] = fetch_table("book")["file"]
            rec["publication_tx"] = conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
        for key, value in payload.items():
            encoded = dump_strict_json(value)
            if key == "file":
                conn.execute("INSERT INTO deliveries VALUES (?,?)", (rec["tx"], encoded))
                conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, rec["tx"]))
            else:
                conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, rec["tx"]))
        publish_pending()
        rec["filings"] = count_filings()
        rec["available"] = list(fetch_table("notices"))
        if "seal/0" in payload and policy["gate"] not in rec["available"]:
            rec["pending_reply"] = policy["gate"]
        return rec

    routes = {
        "read": op_read,
        "replay_inspect": op_replay_inspect,
        "commit": op_commit,
    }

    def execute(actor: int, payload: Any) -> dict[str, Any]:
        with transaction():
            publish_pending()
            if payload is None:
                return routes["read"](actor, payload)
            book = fetch_table("book")
            notices = fetch_table("notices")
            err = next(_iter_validation_errors(payload, book, notices, policy, archive_dir), None)
            if err is not None:
                return {"error": err, **log_event(actor, "rejected", payload, err)}
            route_key = "replay_inspect" if ("inspect" in payload and "inspect" in book) else "commit"
            return routes[route_key](actor, payload)

    return execute
