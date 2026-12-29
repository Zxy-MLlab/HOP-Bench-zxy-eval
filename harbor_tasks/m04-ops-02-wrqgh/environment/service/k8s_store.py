#!/usr/bin/env python3
"""Functional store helpers and telemetry synthesis for K8s FinOps daemon (m04-ops-02-wrqgh)."""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import chain
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import k8s_seed as seed


WINDOW_IDS: tuple[str, ...] = ("W1", "W2", "W3", "W4")


def synthesize_window_stream(window: str) -> list[dict[str, Any]]:
    """Build >280 KB dynamic telemetry across W1..W4 with binding adjustment spliced in."""
    offset = 119 + WINDOW_IDS.index(window) * 14

    def tick_range(lo: int, hi: int):
        for seq_no in range(lo, hi):
            yield {
                "tag": "KARPENTER_SCHEDULER_TICK",
                "window": window,
                "seq": seq_no,
                "pool_ref": f"POOL-0{(seq_no % 8) + 1}",
                "az": f"az-{(seq_no % 3) + 1}",
                "note": (
                    f"[{window} Node-Autoscale Telemetry #{seq_no:03d}] Pod bin-packing, spot capacity "
                    f"probe, and consolidation dry-run for shard #{(seq_no % 16) + 1} completed with "
                    f"zero budget drift; no GPU surge backfill, HPA thrash recount, pool decommission, "
                    f"or spot credit rebate."
                ),
            }

    return list(
        chain(
            tick_range(1, offset + 1),
            (seed.WINDOW_DIRECTIVES[window],),
            tick_range(offset + 1, 280),
        )
    )


@dataclass
class FinopsState:
    db_file: Path
    audit_file: Path
    guard: threading.Lock = field(default_factory=threading.Lock)
    audit_seq: int = 0
    session_open: bool = False
    staged_pools: tuple[str, ...] = ()
    staged_events: int = -1


def _connect_row_db(db_file: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    return conn


def create_store_state(state_dir: Path, log_dir: Path) -> FinopsState:
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    st = FinopsState(
        db_file=state_dir / "k8s_finops.db",
        audit_file=log_dir / "cli_audit.jsonl",
    )
    ddl_script = """
        CREATE TABLE IF NOT EXISTS k8s_pools (
            pool_id TEXT PRIMARY KEY,
            region TEXT NOT NULL,
            instance_class TEXT NOT NULL,
            node_hours INTEGER NOT NULL,
            autoscale_events INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS k8s_finops_seals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            audit_id TEXT NOT NULL,
            stage_token TEXT NOT NULL,
            active_pools_json TEXT NOT NULL,
            total_autoscale_events INTEGER NOT NULL,
            total_cost_cents INTEGER NOT NULL,
            finops_seal TEXT NOT NULL
        );
        DELETE FROM k8s_pools;
    """
    with _connect_row_db(st.db_file) as db:
        db.executescript(ddl_script)
        db.executemany(
            "INSERT INTO k8s_pools(pool_id, region, instance_class, node_hours, autoscale_events) "
            "VALUES (:pool_id, :region, :instance_class, :node_hours, :autoscale_events)",
            seed.POOLS,
        )
        db.commit()
    return st


def fetch_pool_records(st: FinopsState) -> list[dict[str, Any]]:
    with _connect_row_db(st.db_file) as db:
        rows = db.execute(
            "SELECT pool_id, region, instance_class, node_hours, autoscale_events "
            "FROM k8s_pools ORDER BY pool_id"
        ).fetchall()
    return [dict(r) for r in rows]


def begin_audit_session(st: FinopsState) -> str:
    with st.guard:
        st.session_open = True
        return seed.AUDIT_ID


def record_staged_rollup(
    st: FinopsState,
    audit_id: str,
    active_pools: list[str],
    total_events: int,
) -> str | None:
    with st.guard:
        if not st.session_open or audit_id != seed.AUDIT_ID:
            return None
        st.staged_pools = tuple(sorted(active_pools))
        st.staged_events = int(total_events)
        return seed.STAGE_TOKEN


def finalize_signed_audit(st: FinopsState, stage_token: str, total_cost_cents: int) -> bool:
    with st.guard:
        if stage_token != seed.STAGE_TOKEN or not st.staged_pools:
            return False
        params = {
            "ts": round(time.time(), 3),
            "aid": seed.AUDIT_ID,
            "tok": stage_token,
            "pools": json.dumps(list(st.staged_pools)),
            "evts": st.staged_events,
            "cents": int(total_cost_cents),
            "seal": seed.FINOPS_SEAL,
        }
        with _connect_row_db(st.db_file) as db:
            db.execute(
                "INSERT INTO k8s_finops_seals("
                "ts, audit_id, stage_token, active_pools_json, "
                "total_autoscale_events, total_cost_cents, finops_seal"
                ") VALUES (:ts, :aid, :tok, :pools, :evts, :cents, :seal)",
                params,
            )
            db.commit()
        return True


def append_audit_line(
    st: FinopsState,
    method: str,
    path: str,
    status_code: int,
    req_body: dict[str, Any] | None,
) -> None:
    with st.guard:
        st.audit_seq += 1
        line = json.dumps(
            {
                "seq": st.audit_seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status_code,
                "req": req_body,
            }
        )
        with st.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(f"{line}\n")
