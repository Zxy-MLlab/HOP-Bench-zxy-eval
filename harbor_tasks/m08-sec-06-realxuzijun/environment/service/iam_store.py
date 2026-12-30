#!/usr/bin/env python3
"""Functional SQLite storage, digest, workspace-wipe, and audit helpers for m08-sec-06-realxuzijun."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from iam_principals import OPENING_PRINCIPALS

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS iam_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS window_rollovers (
        window TEXT PRIMARY KEY,
        parent_digest TEXT NOT NULL,
        rollover_digest TEXT NOT NULL,
        principals_json TEXT NOT NULL,
        committed_at REAL NOT NULL
    )
    """,
)

INITIAL_META_PAIRS = (
    ("opening_locked", "0"),
    ("finalized", "0"),
    ("wipe_count", "0"),
)


def compute_window_digest(window: str, parent_digest: str, principals: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"window": window, "parent_digest": parent_digest, "principals": principals},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()[:24]


def bootstrap_store(db_path: Path, log_dir: Path) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        for stmt in SCHEMA_STATEMENTS:
            conn.execute(stmt)
        conn.executemany("INSERT OR IGNORE INTO iam_meta (k, v) VALUES (?, ?)", INITIAL_META_PAIRS)
        conn.commit()
    return log_dir / "audit.jsonl"


def read_meta_map(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT k, v FROM iam_meta").fetchall())


def read_meta_key(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT v FROM iam_meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else default


def upsert_meta_key(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO iam_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        (key, value),
    )


def fetch_rollover_map(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    cursor = conn.execute(
        "SELECT window, parent_digest, rollover_digest, principals_json FROM window_rollovers"
    )
    return {
        win: {
            "window": win,
            "parent_digest": p_dig,
            "rollover_digest": r_dig,
            "principals": json.loads(blob),
        }
        for win, p_dig, r_dig, blob in cursor.fetchall()
    }


def normalize_principal_payload(raw_map: Any) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    expected_ids = set(OPENING_PRINCIPALS.keys())
    if not isinstance(raw_map, dict) or set(raw_map.keys()) != expected_ids:
        return None, "principals_incomplete"

    cleaned: dict[str, dict[str, Any]] = {}
    for pid in sorted(expected_ids):
        rec = raw_map[pid]
        if not isinstance(rec, dict):
            return None, f"invalid_principal_entry:{pid}"
        try:
            cleaned[pid] = {
                "account": str(rec["account"]),
                "active_keys": int(rec["active_keys"]),
                "revoked_keys": int(rec["revoked_keys"]),
                "key_generation": int(rec["key_generation"]),
                "exposure_score": round(float(rec["exposure_score"]), 1),
                "attestation_state": str(rec["attestation_state"]),
                "compliance_verdict": str(rec["compliance_verdict"]),
            }
        except (KeyError, TypeError, ValueError):
            return None, f"malformed_fields:{pid}"
    return cleaned, None


def commit_window_rollover(
    conn: sqlite3.Connection,
    window: str,
    parent_digest: str,
    normalized: dict[str, dict[str, Any]],
) -> str:
    digest = compute_window_digest(window, parent_digest, normalized)
    conn.execute(
        "INSERT INTO window_rollovers (window, parent_digest, rollover_digest, principals_json, committed_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (window, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
    )
    upsert_meta_key(conn, "opening_locked", "1")
    prior_wipes = int(read_meta_key(conn, "wipe_count", "0") or "0")
    upsert_meta_key(conn, "wipe_count", str(prior_wipes + 1))
    conn.commit()
    return digest


def mark_audit_finalized(conn: sqlite3.Connection) -> None:
    upsert_meta_key(conn, "finalized", "1")
    conn.commit()


def clear_work_directory(workspace: Path) -> int:
    work_root = workspace / "work"
    work_root.mkdir(parents=True, exist_ok=True)
    purged = 0
    for entry in list(work_root.iterdir()):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        purged += 1
    return purged


def existing_audit_seq(audit_path: Path) -> int:
    if not audit_path.exists():
        return 0
    return sum(1 for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip())


def record_audit_event(
    audit_path: Path,
    seq: int,
    method: str,
    path: str,
    status: int,
    detail: dict[str, Any] | None = None,
) -> None:
    entry = {
        "seq": seq,
        "ts": round(time.time(), 3),
        "method": method,
        "path": path,
        "status": status,
        "detail": detail or {},
    }
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
