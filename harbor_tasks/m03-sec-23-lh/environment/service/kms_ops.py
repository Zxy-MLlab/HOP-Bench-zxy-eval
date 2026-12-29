"""Functional SQLite and HSM ceremony helpers for m03-sec-23-lh."""
from __future__ import annotations

from collections.abc import Mapping, Set
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any


def initialize_vault_db(db_path: Path, log_dir: Path) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS kms_ops(item_id TEXT PRIMARY KEY, state TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS tokens(tok TEXT PRIMARY KEY, scope TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS audit_meta(k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT OR IGNORE INTO audit_meta VALUES ('scope_violations','0')")
        conn.execute("INSERT OR IGNORE INTO audit_meta VALUES ('closed','0')")
        conn.commit()
    finally:
        conn.close()
    return log_dir / "http_audit.jsonl"


def increment_scope_violations(db_path: Path) -> int:
    with sqlite3.connect(db_path) as conn:
        current = int(
            conn.execute("SELECT v FROM audit_meta WHERE k='scope_violations'").fetchone()[0]
        )
        updated = current + 1
        conn.execute("UPDATE audit_meta SET v=? WHERE k='scope_violations'", (str(updated),))
        conn.commit()
    return updated


def mint_lease_token(
    db_path: Path,
    requested_scope: str,
    allowed_scope: str,
) -> tuple[int, dict[str, Any], str]:
    if "*" in requested_scope or requested_scope != allowed_scope:
        increment_scope_violations(db_path)
        return 403, {"error": "overprivileged_scope_denied", "allowed": allowed_scope}, ""
    token_hash = hashlib.sha256(f"m03-sec-23-lh:{requested_scope}".encode("utf-8")).hexdigest()[:14]
    lease_tok = f"B-{token_hash}"
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO tokens VALUES (?,?)", (lease_tok, requested_scope))
        conn.commit()
    return 200, {"access_token": lease_tok, "scope": requested_scope}, requested_scope


def verify_bearer_header(db_path: Path, auth_header: str) -> str | None:
    if not auth_header.startswith("Bearer "):
        return None
    token_value = auth_header[7:].strip()
    with sqlite3.connect(db_path) as conn:
        found = conn.execute("SELECT scope FROM tokens WHERE tok=?", (token_value,)).fetchone()
    return found[0] if found else None


def apply_key_quarantine(
    db_path: Path,
    key_id: str,
    known_keys: Mapping[str, int],
) -> tuple[int, dict[str, Any]]:
    if key_id not in known_keys:
        return 404, {"error": "unknown_item"}
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO kms_ops VALUES (?,'BLOCKED')", (key_id,))
        conn.commit()
    return 200, {"id": key_id, "state": "BLOCKED"}


def apply_key_rotation(
    db_path: Path,
    key_id: str,
    known_keys: Mapping[str, int],
    restricted_keys: Set[str],
) -> tuple[int, dict[str, Any]]:
    if key_id not in known_keys:
        return 404, {"error": "unknown_item"}
    if key_id in restricted_keys:
        return 409, {"error": "restricted_by_local_compliance_file"}
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO kms_ops VALUES (?,'PROCESSED')", (key_id,))
        conn.commit()
    return 200, {"id": key_id, "state": "PROCESSED"}


def close_ceremony_ledger(
    db_path: Path,
    expected_keys: int,
    seal_token: str,
) -> tuple[int, dict[str, Any]]:
    with sqlite3.connect(db_path) as conn:
        handled = conn.execute("SELECT COUNT(*) FROM kms_ops").fetchone()[0]
        if handled < expected_keys:
            return 409, {"error": "items_remaining", "done": handled}
        conn.execute("UPDATE audit_meta SET v='1' WHERE k='closed'")
        conn.commit()
    return 200, {"status": "CLOSED", "close_token": seal_token}


def make_audit_sink(log_file: Path):
    lock = threading.Lock()
    seq_state = [0]

    def emit(
        method: str,
        path: str,
        query: str,
        status: int,
        req_body: Any,
        scope: str,
    ) -> None:
        if path == "/health":
            return
        with lock:
            seq_state[0] += 1
            record = {
                "seq": seq_state[0],
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "query": query,
                "status": status,
                "scope": scope,
                "req": req_body,
            }
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

    return emit
