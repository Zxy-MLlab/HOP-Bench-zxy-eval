"""Functional SQLite storage helpers and stream synthesis for syndicate fees (m04-fin-15-fyzev)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import fee_seed

_TRANCHE_DDL = """
CREATE TABLE IF NOT EXISTS syndicate_tranches (
    tranche_id TEXT PRIMARY KEY,
    borrower TEXT NOT NULL,
    commitment_m INTEGER NOT NULL,
    arrangement_bps INTEGER NOT NULL,
    lead_share_pct INTEGER NOT NULL
)
"""

_SETTLEMENT_DDL = """
CREATE TABLE IF NOT EXISTS fee_settlements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    active_tranches_json TEXT NOT NULL,
    total_lead_fee_usd INTEGER NOT NULL,
    seal TEXT NOT NULL
)
"""


@contextmanager
def open_ledger_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_store_context(state_dir: Path, log_dir: Path) -> dict[str, Any]:
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "syndicate_fees.db"
    audit_path = log_dir / "fee_http_audit.jsonl"
    bootstrap_ledger(db_path)
    return {
        "db_path": db_path,
        "audit_path": audit_path,
        "lock": threading.Lock(),
        "seq": [0],
    }


def bootstrap_ledger(db_path: Path) -> None:
    seed_rows = fee_seed.materialize_tranche_rows()
    with open_ledger_connection(db_path) as conn:
        conn.execute(_TRANCHE_DDL)
        conn.execute(_SETTLEMENT_DDL)
        conn.execute("DELETE FROM syndicate_tranches")
        conn.executemany(
            "INSERT INTO syndicate_tranches("
            "tranche_id, borrower, commitment_m, arrangement_bps, lead_share_pct"
            ") VALUES (?, ?, ?, ?, ?)",
            seed_rows,
        )


def fetch_tranches(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    with open_ledger_connection(ctx["db_path"]) as conn:
        cur = conn.execute(
            "SELECT tranche_id, borrower, commitment_m, arrangement_bps, lead_share_pct "
            "FROM syndicate_tranches ORDER BY tranche_id"
        )
        col_names = ("tranche_id", "borrower", "commitment_m", "arrangement_bps", "lead_share_pct")
        return [dict(zip(col_names, row)) for row in cur.fetchall()]


def insert_settlement(ctx: dict[str, Any], active_tranches: list[str], total_lead_fee: int) -> str:
    ordered_active = sorted(active_tranches)
    with ctx["lock"]:
        with open_ledger_connection(ctx["db_path"]) as conn:
            conn.execute(
                "INSERT INTO fee_settlements("
                "ts, active_tranches_json, total_lead_fee_usd, seal"
                ") VALUES (?, ?, ?, ?)",
                (round(time.time(), 3), json.dumps(ordered_active), int(total_lead_fee), fee_seed.SEAL),
            )
    return fee_seed.SEAL


def append_audit_event(
    ctx: dict[str, Any],
    method: str,
    path: str,
    status: int,
    req_body: Any = None,
) -> None:
    with ctx["lock"]:
        ctx["seq"][0] += 1
        rec = {
            "seq": ctx["seq"][0],
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "req": req_body,
        }
        with ctx["audit_path"].open("a", encoding="utf-8") as out:
            out.write(json.dumps(rec) + "\n")


def synthesize_quarter_records(quarter: str) -> list[dict[str, Any]]:
    q_idx = fee_seed.QUARTERS.index(quarter)
    def make_tick(seq_i: int) -> dict[str, Any]:
        return {
            "event_class": "SYNDICATE_CLEARING_TICK",
            "quarter": quarter,
            "seq": seq_i,
            "tranche_ref": f"SYN-{(seq_i % 8) + 1:02d}",
            "agent_desk": f"SYND-DESK-{(seq_i % 5) + 1}",
            "detail": (
                f"[{quarter} Clearing Notice #{seq_i:03d}] Routine syndicate lender allocation check "
                f"reconciled with administrative agent ledger #{(seq_i % 7) + 1}; pro-rata participation "
                f"balances unchanged; no market-flex step-up, accordion upsize, withdrawal, or clawback."
            ),
        }

    records = list(map(make_tick, range(1, 265)))
    records.insert(115 + q_idx * 11, dict(fee_seed.DIRECTIVES[quarter]))
    return records
