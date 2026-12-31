"""SQL-table-driven persistence and trace spool for m03-sec-24-lh firewall CAB."""
from __future__ import annotations

import itertools
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

_SCHEMA_SCRIPT = """
CREATE TABLE IF NOT EXISTS fw_ops(rid TEXT PRIMARY KEY, status TEXT);
CREATE TABLE IF NOT EXISTS approvals(rid TEXT PRIMARY KEY, code TEXT);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
INSERT OR IGNORE INTO state VALUES ('revoked_hits','0');
INSERT OR IGNORE INTO state VALUES ('elevation_challenged','0');
INSERT OR IGNORE INTO state VALUES ('closed','0');
"""

_SQL = {
    "get_state": "SELECT v FROM state WHERE k=?",
    "set_state": "UPDATE state SET v=? WHERE k=?",
    "put_approval": "INSERT OR REPLACE INTO approvals VALUES (?,?)",
    "get_approval": "SELECT code FROM approvals WHERE rid=?",
    "put_op": "INSERT OR REPLACE INTO fw_ops VALUES (?,?)",
    "count_ops": "SELECT COUNT(*) FROM fw_ops",
}


class TraceSpool:
    def __init__(self, target_dir: Path) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        self._file = target_dir / "http_audit.jsonl"
        self._guard = threading.Lock()
        self._seq_iter = itertools.count(1)

    def emit(self, verb: str, route: str, qs: str, code: int, body: Any) -> None:
        if route == "/health":
            return
        with self._guard:
            row = {
                "seq": next(self._seq_iter),
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "query": qs,
                "status": code,
                "req": body,
            }
            line = json.dumps(row) + "\n"
            with open(self._file, "a", encoding="utf-8") as stream:
                stream.write(line)


class CabStateStore:
    def __init__(self, sqlite_path: Path, audit_dir: Path) -> None:
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(sqlite_path, check_same_thread=False)
        self._db_lock = threading.Lock()
        self._spool = TraceSpool(audit_dir)
        with self._db_lock:
            self._conn.executescript(_SCHEMA_SCRIPT)
            self._conn.commit()

    def _run(self, key: str, params: tuple[Any, ...] = (), *, fetch: bool = False):
        stmt = _SQL[key]
        with self._db_lock:
            cur = self._conn.execute(stmt, params)
            if fetch:
                return cur.fetchone()
            self._conn.commit()
            return None

    def bump_revoked_counter(self) -> int:
        with self._db_lock:
            val = int(self._conn.execute(_SQL["get_state"], ("revoked_hits",)).fetchone()[0]) + 1
            self._conn.execute(_SQL["set_state"], (str(val), "revoked_hits"))
            self._conn.commit()
            return val

    def save_signoff(self, rule_id: str, code: str) -> None:
        self._run("put_approval", (rule_id, code))

    def fetch_signoff(self, rule_id: str) -> str | None:
        row = self._run("get_approval", (rule_id,), fetch=True)
        return row[0] if row else None

    def record_rule_decision(self, rule_id: str, status: str) -> None:
        self._run("put_op", (rule_id, status))

    def count_decided_rules(self) -> int:
        return int(self._run("count_ops", fetch=True)[0])

    def is_elevation_challenged(self) -> bool:
        row = self._run("get_state", ("elevation_challenged",), fetch=True)
        return bool(row and row[0] == "1")

    def mark_elevation_challenged(self) -> None:
        self._run("set_state", ("1", "elevation_challenged"))

    def mark_cab_closed(self) -> None:
        self._run("set_state", ("1", "closed"))

    def append_trace(self, method: str, path: str, query: str, status: int, req_body: Any) -> None:
        self._spool.emit(method, path, query, status, req_body)
