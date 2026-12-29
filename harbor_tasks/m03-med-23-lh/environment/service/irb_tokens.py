"""Bearer minting, scope verification, and SQLite ledger for m03-med-23-lh."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    ts: float
    method: str
    path: str
    query: str
    status: int
    scope: str
    req: Any

    def encode_line(self) -> str:
        return json.dumps(
            {
                "seq": self.seq,
                "ts": self.ts,
                "method": self.method,
                "path": self.path,
                "query": self.query,
                "status": self.status,
                "scope": self.scope,
                "req": self.req,
            }
        ) + "\n"


def derive_bearer_string(scope_value: str) -> str:
    seed = f"m03-med-23-lh:{scope_value}".encode("utf-8")
    return "B-" + hashlib.sha256(seed).hexdigest()[:14]


def extract_bearer_token(header_text: str) -> str | None:
    parts = header_text.split(None, 1)
    if len(parts) != 2 or parts[0] != "Bearer":
        return None
    stripped = parts[1].strip()
    return stripped or None


class TokenVaultStore:
    DDL = (
        "CREATE TABLE IF NOT EXISTS trial_ops(item_id TEXT PRIMARY KEY, state TEXT)",
        "CREATE TABLE IF NOT EXISTS tokens(tok TEXT PRIMARY KEY, scope TEXT)",
        "CREATE TABLE IF NOT EXISTS audit_meta(k TEXT PRIMARY KEY, v TEXT)",
        "INSERT OR IGNORE INTO audit_meta VALUES ('scope_violations','0')",
        "INSERT OR IGNORE INTO audit_meta VALUES ('closed','0')",
    )

    def __init__(self, sqlite_path: Path, audit_dir: Path) -> None:
        self._db_file = sqlite_path
        self._audit_log = audit_dir / "http_audit.jsonl"
        self._mutex = threading.RLock()
        self._seq = 0
        self._db_file.parent.mkdir(parents=True, exist_ok=True)
        audit_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_file)
        try:
            for ddl in self.DDL:
                conn.execute(ddl)
            conn.commit()
        finally:
            conn.close()

    def record_scope_violation(self) -> int:
        conn = sqlite3.connect(self._db_file)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT v FROM audit_meta WHERE k='scope_violations'").fetchone()
            bumped = int(row["v"]) + 1
            conn.execute("UPDATE audit_meta SET v=? WHERE k='scope_violations'", (str(bumped),))
            conn.commit()
            return bumped
        finally:
            conn.close()

    def mint_scoped_bearer(self, scope: str) -> str:
        bearer = derive_bearer_string(scope)
        conn = sqlite3.connect(self._db_file)
        try:
            conn.execute("INSERT OR REPLACE INTO tokens VALUES (?,?)", (bearer, scope))
            conn.commit()
        finally:
            conn.close()
        return bearer

    def lookup_bearer_scope(self, auth_header: str) -> str | None:
        token = extract_bearer_token(auth_header)
        if token is None:
            return None
        conn = sqlite3.connect(self._db_file)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT scope FROM tokens WHERE tok=?", (token,)).fetchone()
            return str(row["scope"]) if row is not None else None
        finally:
            conn.close()

    def set_trial_state(self, subject_id: str, new_state: str) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.execute("INSERT OR REPLACE INTO trial_ops VALUES (?,?)", (subject_id, new_state))
            conn.commit()
        finally:
            conn.close()

    def count_completed(self) -> int:
        conn = sqlite3.connect(self._db_file)
        try:
            (total,) = conn.execute("SELECT COUNT(*) FROM trial_ops").fetchone()
            return int(total)
        finally:
            conn.close()

    def mark_closed(self) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.execute("UPDATE audit_meta SET v='1' WHERE k='closed'")
            conn.commit()
        finally:
            conn.close()

    def log_exchange(
        self,
        method: str,
        path: str,
        query: str,
        status: int,
        req_body: Any,
        scope_tag: str = "",
    ) -> None:
        if path == "/health":
            return
        with self._mutex:
            self._seq += 1
            rec = AuditRecord(
                seq=self._seq,
                ts=round(time.time(), 3),
                method=method,
                path=path,
                query=query,
                status=status,
                scope=scope_tag,
                req=req_body,
            )
            with self._audit_log.open("a", encoding="utf-8") as fh:
                fh.write(rec.encode_line())
