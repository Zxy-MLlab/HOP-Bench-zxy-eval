"""Functional SQLite, audit-log, and stream-builder helpers for m04-sec-15-fyzev."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import apigw_seed

QUARTER_LIST: tuple[str, ...] = ("Q1", "Q2", "Q3", "Q4")


@contextlib.contextmanager
def sqlite_tx(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_apigw_db(state_dir: Path, log_dir: Path) -> tuple[Path, Path]:
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "apigw_ledger.db"
    log_file = log_dir / "apigw_audit.jsonl"
    with sqlite_tx(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS gateways ("
            "gateway_id TEXT PRIMARY KEY, pop_region TEXT, burst_incidents INTEGER, "
            "severity_weight INTEGER, bypass_tokens INTEGER)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS quarter_checkpoints ("
            "quarter_id TEXT PRIMARY KEY, directive_id TEXT, ts REAL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS reconciliations ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, active_json TEXT, "
            "retired_json TEXT, total_score INTEGER, ts REAL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ledger_seals ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, total_score INTEGER, "
            "ledger_seal TEXT, ts REAL)"
        )
        for gw in apigw_seed.GATEWAYS:
            conn.execute(
                "INSERT OR REPLACE INTO gateways VALUES (?, ?, ?, ?, ?)",
                (
                    gw["gateway_id"],
                    gw["pop_region"],
                    gw["burst_incidents"],
                    gw["severity_weight"],
                    gw["bypass_tokens"],
                ),
            )
    return db_path, log_file


def append_audit_line(
    log_file: Path,
    lock: threading.Lock,
    seq_counter: list[int],
    method: str,
    path: str,
    status: int,
    req_body: dict[str, Any] | None,
) -> None:
    with lock:
        seq_counter[0] += 1
        line = json.dumps(
            {
                "seq": seq_counter[0],
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
            }
        )
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def upsert_checkpoint(db_path: Path, lock: threading.Lock, qid: str, directive_id: str) -> None:
    with lock, sqlite_tx(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO quarter_checkpoints VALUES (?, ?, ?)",
            (qid, directive_id, round(time.time(), 3)),
        )


def insert_reconciliation(
    db_path: Path,
    lock: threading.Lock,
    active_gateways: list[str],
    retired_gateways: list[str],
    total_score: int,
) -> None:
    with lock, sqlite_tx(db_path) as conn:
        conn.execute(
            "INSERT INTO reconciliations (active_json, retired_json, total_score, ts) "
            "VALUES (?, ?, ?, ?)",
            (
                json.dumps(sorted(active_gateways)),
                json.dumps(sorted(retired_gateways)),
                int(total_score),
                round(time.time(), 3),
            ),
        )


def insert_ledger_seal(db_path: Path, lock: threading.Lock, total_score: int) -> str:
    with lock, sqlite_tx(db_path) as conn:
        conn.execute(
            "INSERT INTO ledger_seals (total_score, ledger_seal, ts) VALUES (?, ?, ?)",
            (int(total_score), apigw_seed.LEDGER_SEAL, round(time.time(), 3)),
        )
    return apigw_seed.LEDGER_SEAL


def generate_quarter_payload(qid: str) -> dict[str, Any]:
    q_idx = QUARTER_LIST.index(qid)
    q_slug = qid.lower()
    entries = list(
        map(
            lambda seq_num: {
                "tag": "RATE_LIMIT_HEARTBEAT",
                "quarter": qid,
                "seq": seq_num,
                "node": f"kong-edge-{q_slug}-{(seq_num % 8) + 1:02d}",
                "detail": (
                    f"[{qid} Edge Rate-Limit Telemetry #{seq_num:03d}] Sampled sliding-window Redis quota "
                    f"bucket #{seq_num % 23} and upstream latency percentile; steady traffic envelope with "
                    f"no burst-threshold breach, bypass-token grant, or gateway retirement recorded."
                ),
            },
            range(1, 261),
        )
    )
    entries.insert(110 + q_idx * 9, apigw_seed.DIRECTIVES[qid])
    return {"quarter": qid, "record_count": len(entries), "records": entries}
