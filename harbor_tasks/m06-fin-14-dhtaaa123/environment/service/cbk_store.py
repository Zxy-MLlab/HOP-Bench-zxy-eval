"""Functional SQLite storage and audit helpers for m06-fin-14-dhtaaa123."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import cbk_seed as seed


def create_runtime(state_dir: Path, log_dir: Path) -> dict[str, Any]:
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    db_file = state_dir / "chargeback_2pc.db"
    runtime: dict[str, Any] = {
        "db_file": db_file,
        "audit_file": log_dir / "cbk_2pc_audit.jsonl",
        "lock": threading.RLock(),
        "seq": 0,
        "cases": {row["case_id"]: row for row in seed.CASES},
        "fired": set(),
    }
    bootstrap_tables(db_file)
    return runtime


@contextmanager
def tx(db_file: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def bootstrap_tables(db_file: Path) -> None:
    statements = (
        "CREATE TABLE IF NOT EXISTS cbk_holds ("
        "case_id TEXT PRIMARY KEY, hold_token TEXT NOT NULL, "
        "refund_cents INTEGER NOT NULL, status TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS cbk_refunds ("
        "case_id TEXT PRIMARY KEY, hold_token TEXT NOT NULL, "
        "arn_code TEXT NOT NULL, refund_cents INTEGER NOT NULL, "
        "merchant_id TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS cbk_settlement_seal ("
        "id INTEGER PRIMARY KEY CHECK(id = 1), refund_count INTEGER NOT NULL, "
        "total_refund_cents INTEGER NOT NULL, network_digest TEXT NOT NULL)",
    )
    with tx(db_file) as conn:
        for ddl in statements:
            conn.execute(ddl)


def append_audit_event(
    rt: dict[str, Any],
    method: str,
    path: str,
    status: int,
    req_body: dict[str, Any] | None,
    note: str,
) -> None:
    with rt["lock"]:
        rt["seq"] += 1
        entry = {
            "seq": rt["seq"],
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "req": req_body,
            "note": note,
        }
        with rt["audit_file"].open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


def query_refunds(rt: dict[str, Any]) -> list[dict[str, Any]]:
    with tx(rt["db_file"]) as conn:
        rows = conn.execute(
            "SELECT case_id, hold_token, arn_code, refund_cents, merchant_id "
            "FROM cbk_refunds ORDER BY case_id"
        ).fetchall()
    return [dict(r) for r in rows]


def place_hold(rt: dict[str, Any], case_id: str) -> tuple[int, dict[str, Any], str]:
    case = rt["cases"].get(case_id)
    if case is None:
        return 404, {"error": "unknown_case", "case_id": case_id}, ""
    if case["status"] != "APPROVED":
        return 400, {"error": "disputed_case_ineligible", "case_id": case_id}, "INELIGIBLE_ATTEMPT"
    hold_token = f"HLD-{case_id}"
    with rt["lock"], tx(rt["db_file"]) as conn:
        if conn.execute("SELECT 1 FROM cbk_holds WHERE case_id=?", (case_id,)).fetchone():
            return 409, {"error": "duplicate_hold", "case_id": case_id}, "DUPLICATE_ATTEMPT"
        conn.execute(
            "INSERT INTO cbk_holds (case_id, hold_token, refund_cents, status) "
            "VALUES (?, ?, ?, 'HELD')",
            (case_id, hold_token, case["refund_cents"]),
        )
    return 200, {"case_id": case_id, "hold_token": hold_token, "status": "HELD"}, ""


def commit_refund(
    rt: dict[str, Any],
    case_id: str,
    hold_token: str,
) -> tuple[int, dict[str, Any], str]:
    case = rt["cases"].get(case_id)
    if case is None:
        return 404, {"error": "unknown_case", "case_id": case_id}, ""
    if case["status"] != "APPROVED":
        return 400, {"error": "disputed_case_ineligible", "case_id": case_id}, "INELIGIBLE_ATTEMPT"
    with rt["lock"], tx(rt["db_file"]) as conn:
        if conn.execute("SELECT 1 FROM cbk_refunds WHERE case_id=?", (case_id,)).fetchone():
            return 409, {"error": "duplicate_refund", "case_id": case_id}, "DUPLICATE_ATTEMPT"
        hold_row = conn.execute(
            "SELECT hold_token FROM cbk_holds WHERE case_id=?",
            (case_id,),
        ).fetchone()
        if not hold_row or hold_row["hold_token"] != hold_token:
            return 400, {"error": "missing_or_invalid_hold", "case_id": case_id}, ""
        inject_faults = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
        if inject_faults and case_id == seed.PRE_COMMIT_503_CASE and case_id not in rt["fired"]:
            rt["fired"].add(case_id)
            return (
                503,
                {
                    "error": "card_switch_busy",
                    "fault_mode": "fault_pre_commit",
                    "committed": False,
                    "case_id": case_id,
                },
                "INJECTED_503",
            )
        arn_code = f"ARN-{case_id}"
        conn.execute(
            "INSERT INTO cbk_refunds (case_id, hold_token, arn_code, refund_cents, merchant_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (case_id, hold_token, arn_code, case["refund_cents"], case["merchant_id"]),
        )
        conn.execute("UPDATE cbk_holds SET status='REFUNDED' WHERE case_id=?", (case_id,))
        if inject_faults and case_id == seed.POST_COMMIT_504_CASE and case_id not in rt["fired"]:
            rt["fired"].add(case_id)
            return (
                504,
                {
                    "error": "acquirer_gateway_timeout",
                    "fault_mode": "fault_post_commit",
                    "case_id": case_id,
                },
                "INJECTED_504",
            )
    return (
        200,
        {
            "status": "REFUNDED",
            "case_id": case_id,
            "hold_token": hold_token,
            "arn_code": arn_code,
            "refund_cents": case["refund_cents"],
        },
        "",
    )


def seal_settlement(rt: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
    with rt["lock"], tx(rt["db_file"]) as conn:
        rows = conn.execute("SELECT refund_cents FROM cbk_refunds").fetchall()
        refund_count = len(rows)
        total_cents = sum(int(r["refund_cents"]) for r in rows)
        conn.execute(
            "INSERT OR REPLACE INTO cbk_settlement_seal "
            "(id, refund_count, total_refund_cents, network_digest) VALUES (1, ?, ?, ?)",
            (refund_count, total_cents, seed.NETWORK_DIGEST),
        )
    return (
        200,
        {
            "sealed": True,
            "refund_count": refund_count,
            "total_refund_cents": total_cents,
            "network_digest": seed.NETWORK_DIGEST,
        },
        "",
    )
