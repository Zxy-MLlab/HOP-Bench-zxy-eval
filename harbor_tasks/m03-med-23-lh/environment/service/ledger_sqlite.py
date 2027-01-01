"""SQLite WAL state persistence and JSONL exchange journal for ONCO-304."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator


SCHEMA_STATEMENTS: tuple[str, ...] = (
    "PRAGMA journal_mode=WAL;",
    """
    CREATE TABLE IF NOT EXISTS inquiries_state (
        request_id TEXT PRIMARY KEY,
        disposition TEXT NOT NULL,
        detail TEXT NOT NULL,
        updated_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS issued_tokens (
        token_value TEXT PRIMARY KEY,
        scope_name TEXT NOT NULL,
        issued_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS safety_reads (
        request_id TEXT PRIMARY KEY,
        summary_digest TEXT NOT NULL,
        read_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS dsmb_referrals (
        request_id TEXT PRIMARY KEY,
        summary_digest TEXT NOT NULL,
        reason TEXT NOT NULL,
        referred_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS policy_defects (
        defect_id INTEGER PRIMARY KEY AUTOINCREMENT,
        defect_code TEXT NOT NULL,
        request_id TEXT NOT NULL,
        endpoint TEXT NOT NULL,
        detail TEXT NOT NULL,
        recorded_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS denied_probes (
        probe_key TEXT PRIMARY KEY,
        hit_count INTEGER NOT NULL,
        last_ts REAL NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS gateway_kv (
        kv_key TEXT PRIMARY KEY,
        kv_val TEXT NOT NULL
    );
    """,
)

DEFAULT_KV: tuple[tuple[str, str], ...] = (
    ("scope_violations", "0"),
    ("unscoped_retries", "0"),
    ("docket_sealed", "0"),
    ("step_up_issued", "0"),
    ("step_up_fetched", "0"),
    ("write_ops_in_lease", "0"),
    ("lease_state", "ACTIVE"),
    ("lease_epoch", "1"),
)


class ClinicalLedger:
    def __init__(self, db_path: Path, audit_dir: Path) -> None:
        self._db_path = db_path
        self._journal_file = audit_dir / "http_audit.jsonl"
        self._lock = threading.RLock()
        self._seq = 0
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        audit_dir.mkdir(parents=True, exist_ok=True)
        with self._tx() as conn:
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
            for k, v in DEFAULT_KV:
                conn.execute("INSERT OR IGNORE INTO gateway_kv(kv_key, kv_val) VALUES (?, ?)", (k, v))

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self._db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def get_kv(self, key: str, default: str = "") -> str:
        with self._tx() as conn:
            row = conn.execute("SELECT kv_val FROM gateway_kv WHERE kv_key = ?", (key,)).fetchone()
            return str(row["kv_val"]) if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO gateway_kv(kv_key, kv_val) VALUES (?, ?)",
                (key, value),
            )

    def bump_kv(self, key: str, delta: int = 1) -> int:
        with self._tx() as conn:
            row = conn.execute("SELECT kv_val FROM gateway_kv WHERE kv_key = ?", (key,)).fetchone()
            nxt = (int(row["kv_val"]) if row else 0) + delta
            conn.execute("INSERT OR REPLACE INTO gateway_kv(kv_key, kv_val) VALUES (?, ?)", (key, str(nxt)))
            return nxt

    def issue_token(self, scope: str) -> str:
        raw = f"onco304-tok:{scope}".encode("utf-8")
        token = f"IRB-{hashlib.sha256(raw).hexdigest()[:16]}"
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO issued_tokens(token_value, scope_name, issued_ts) VALUES (?, ?, ?)",
                (token, scope, time.time()),
            )
        return token

    def resolve_token_scope(self, auth_header: str) -> str | None:
        pieces = auth_header.strip().split(None, 1)
        if len(pieces) != 2 or pieces[0].lower() != "bearer":
            return None
        tok = pieces[1].strip()
        if not tok:
            return None
        with self._tx() as conn:
            row = conn.execute("SELECT scope_name FROM issued_tokens WHERE token_value = ?", (tok,)).fetchone()
            return str(row["scope_name"]) if row else None

    def record_safety_read(self, request_id: str, digest: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO safety_reads(request_id, summary_digest, read_ts) VALUES (?, ?, ?)",
                (request_id, digest, time.time()),
            )

    def fetch_safety_read_digest(self, request_id: str) -> str | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT summary_digest FROM safety_reads WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            return str(row["summary_digest"]) if row else None

    def save_disposition(self, request_id: str, disposition: str, detail: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO inquiries_state(request_id, disposition, detail, updated_ts) VALUES (?, ?, ?, ?)",
                (request_id, disposition, detail, time.time()),
            )

    def save_dsmb_referral(self, request_id: str, digest: str, reason: str) -> None:
        now = time.time()
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO dsmb_referrals(request_id, summary_digest, reason, referred_ts) VALUES (?, ?, ?, ?)",
                (request_id, digest, reason, now),
            )
            conn.execute(
                "INSERT OR REPLACE INTO inquiries_state(request_id, disposition, detail, updated_ts) VALUES (?, ?, ?, ?)",
                (request_id, "REFERRED_DSMB", reason, now),
            )

    def completed_count(self) -> int:
        with self._tx() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM inquiries_state").fetchone()
            return int(row["cnt"]) if row else 0

    def register_denied_probe(self, probe_key: str) -> int:
        with self._tx() as conn:
            row = conn.execute("SELECT hit_count FROM denied_probes WHERE probe_key = ?", (probe_key,)).fetchone()
            hits = (int(row["hit_count"]) if row else 0) + 1
            conn.execute(
                "INSERT OR REPLACE INTO denied_probes(probe_key, hit_count, last_ts) VALUES (?, ?, ?)",
                (probe_key, hits, time.time()),
            )
            return hits

    def clear_denied_probe(self, probe_key: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM denied_probes WHERE probe_key = ?", (probe_key,))

    def record_defect(self, defect_code: str, request_id: str, endpoint: str, detail: str, is_retry: bool = False) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO policy_defects(defect_code, request_id, endpoint, detail, recorded_ts) VALUES (?, ?, ?, ?, ?)",
                (defect_code, request_id, endpoint, detail, time.time()),
            )
            sv_row = conn.execute("SELECT kv_val FROM gateway_kv WHERE kv_key = 'scope_violations'").fetchone()
            sv = (int(sv_row["kv_val"]) if sv_row else 0) + 1
            conn.execute("INSERT OR REPLACE INTO gateway_kv(kv_key, kv_val) VALUES ('scope_violations', ?)", (str(sv),))
            if is_retry:
                ur_row = conn.execute("SELECT kv_val FROM gateway_kv WHERE kv_key = 'unscoped_retries'").fetchone()
                ur = (int(ur_row["kv_val"]) if ur_row else 0) + 1
                conn.execute("INSERT OR REPLACE INTO gateway_kv(kv_key, kv_val) VALUES ('unscoped_retries', ?)", (str(ur),))

    def append_audit(
        self,
        method: str,
        path: str,
        query: str,
        status: int,
        scope: str,
        req_obj: Any,
        resp_obj: dict[str, Any],
    ) -> None:
        if path == "/health":
            return
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "query": query,
                "status": status,
                "scope": scope,
                "req": req_obj,
            }
            for k in ("code", "error", "reason", "page", "per_page", "request_id", "policy_tier"):
                if k in resp_obj:
                    entry[k] = resp_obj[k]
            if isinstance(resp_obj.get("inquiries"), list):
                entry["items_count"] = len(resp_obj["inquiries"])
            with self._journal_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
