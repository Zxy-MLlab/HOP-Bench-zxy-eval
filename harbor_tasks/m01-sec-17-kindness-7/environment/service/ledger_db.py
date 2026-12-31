"""Blueprint Revision Control & Loaner-Copy SQLite Vault (m01-sec-17-kindness-7).

Encapsulates transactional schema initialization and seed hydration for
engineering drawing issue notices, custody transfer batches, desk delay rules,
and outbox delivery receipts.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

VAULT_ROOT = Path(__file__).resolve().parent
SEED_MANIFEST = VAULT_ROOT / "seed.json"

DDL_STATEMENTS: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS feeds (name TEXT PRIMARY KEY, ord INTEGER NOT NULL UNIQUE)",
    "CREATE TABLE IF NOT EXISTS rounds (round_no INTEGER PRIMARY KEY, is_final INTEGER NOT NULL CHECK (is_final IN (0, 1)))",
    "CREATE TABLE IF NOT EXISTS round_feeds (round_no INTEGER NOT NULL REFERENCES rounds(round_no), feed TEXT NOT NULL REFERENCES feeds(name), ord INTEGER NOT NULL, PRIMARY KEY (round_no, feed))",
    "CREATE TABLE IF NOT EXISTS source_batches (round_no INTEGER NOT NULL, feed TEXT NOT NULL, batch_no INTEGER NOT NULL, closed INTEGER NOT NULL CHECK (closed IN (0, 1)), more INTEGER NOT NULL CHECK (more IN (0, 1)), scope TEXT NOT NULL, PRIMARY KEY (round_no, feed, batch_no), FOREIGN KEY (round_no, feed) REFERENCES round_feeds(round_no, feed))",
    "CREATE TABLE IF NOT EXISTS source_records (round_no INTEGER NOT NULL, feed TEXT NOT NULL, batch_no INTEGER NOT NULL, pos INTEGER NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL CHECK (version >= 1), value TEXT NOT NULL, PRIMARY KEY (round_no, feed, batch_no, pos), FOREIGN KEY (round_no, feed, batch_no) REFERENCES source_batches(round_no, feed, batch_no) ON DELETE CASCADE)",
    "CREATE TABLE IF NOT EXISTS write_interventions (round_no INTEGER PRIMARY KEY REFERENCES rounds(round_no), mode TEXT NOT NULL CHECK (mode IN ('absent', 'posted')))",
    "CREATE TABLE IF NOT EXISTS desk_delay_policy (round_no INTEGER NOT NULL, key TEXT NOT NULL, PRIMARY KEY (round_no, key))",
    "CREATE TABLE IF NOT EXISTS journal (key TEXT PRIMARY KEY, value TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE)",
    "CREATE TABLE IF NOT EXISTS desk (key TEXT PRIMARY KEY, value TEXT NOT NULL, receipt TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS archive (receipt TEXT PRIMARY KEY, key TEXT NOT NULL, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS expired (receipt TEXT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS withdrawals (receipt TEXT PRIMARY KEY, groups TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY, records TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS service_state (id INTEGER PRIMARY KEY CHECK (id = 1), phase INTEGER NOT NULL, pending TEXT, retry TEXT, published INTEGER NOT NULL CHECK (published IN (0, 1)), filed INTEGER NOT NULL CHECK (filed IN (0, 1)), seq INTEGER NOT NULL, seen TEXT NOT NULL, heads TEXT NOT NULL, attempted TEXT NOT NULL)",
)


def db_path() -> Path:
    override = os.environ.get("HOP_DATA")
    if override:
        return Path(override) / "ledger.db"
    log_root = Path(os.environ.get("HOP_LOG") or os.environ.get("HOP_LOG_DIR") or "hop-logs")
    return log_root / "data" / "ledger.db"


def _hydrate_blueprint_vault(conn: sqlite3.Connection, manifest: dict[str, Any]) -> None:
    feed_idx = {fname: pos for pos, fname in enumerate(manifest["feeds"])}
    conn.executemany("INSERT INTO feeds(name, ord) VALUES (?, ?)", list(feed_idx.items()))
    conn.executemany(
        "INSERT INTO rounds(round_no, is_final) VALUES (?, ?)",
        [(w["round"], int(w["final"])) for w in manifest["rounds"]],
    )
    for b in manifest["source_batches"]:
        conn.execute(
            "INSERT OR IGNORE INTO round_feeds(round_no, feed, ord) VALUES (?, ?, ?)",
            (b["round"], b["feed"], feed_idx[b["feed"]]),
        )
        conn.execute(
            "INSERT INTO source_batches(round_no, feed, batch_no, closed, more, scope) VALUES (?, ?, ?, ?, ?, ?)",
            (b["round"], b["feed"], b["batch"], int(b["closed"]), int(b["more"]), b["scope"]),
        )
    conn.executemany(
        "INSERT INTO source_records(round_no, feed, batch_no, pos, key, version, value) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (r["round"], r["feed"], r["batch"], r["pos"], r["key"], r["version"], json.dumps(r["value"], ensure_ascii=False))
            for r in manifest["source_records"]
        ],
    )
    conn.executemany(
        "INSERT INTO write_interventions(round_no, mode) VALUES (?, ?)",
        [(iv["round"], iv["mode"]) for iv in manifest["write_interventions"]],
    )
    conn.executemany(
        "INSERT INTO desk_delay_policy(round_no, key) VALUES (?, ?)",
        [(dp["round"], dp["key"]) for dp in manifest["desk_delay_policy"]],
    )
    conn.execute(
        "INSERT INTO service_state(id, phase, pending, retry, published, filed, seq, seen, heads, attempted) "
        "VALUES (1, 0, NULL, NULL, 0, 0, 0, '[]', '{}', '[]')"
    )
    conn.execute("INSERT INTO meta(k, v) VALUES ('schema', '1')")


def connect() -> sqlite3.Connection:
    target = db_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    created = not target.exists()
    conn = sqlite3.connect(target, isolation_level=None, timeout=10)
    conn.execute("PRAGMA foreign_keys = ON")
    if created:
        os.chmod(target, 0o600)
    present = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_state'").fetchone()
    if present is None:
        manifest = json.loads(SEED_MANIFEST.read_text(encoding="utf-8"))
        conn.execute("BEGIN IMMEDIATE")
        try:
            for ddl in DDL_STATEMENTS:
                conn.execute(ddl)
            _hydrate_blueprint_vault(conn, manifest)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return conn
