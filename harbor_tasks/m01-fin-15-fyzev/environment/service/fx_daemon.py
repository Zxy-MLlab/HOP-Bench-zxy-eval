#!/usr/bin/env python3
"""Unix-Socket JSON-RPC 2.0 + SQLite WAL FX Liquidity Pool & Multi-Correspondent Rebalancing Daemon."""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import socketserver
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

GLOBAL_POOL_CAP_USD = 1200000
SEAL_RECEIPT = "FX-POOL-SEAL-15-W5"

INITIAL_BRANCHES = [
    {
        "branch": "EUR-TARGET2",
        "correspondent": "DEUTSCHE-FFM",
        "backup_correspondent": "BNP-PARIS",
        "currency": "EUR",
        "fx_num": 108,
        "fx_den": 100,
        "credit_limit_usd": 350000,
        "status": "OPEN",
    },
    {
        "branch": "GBP-CHAPS",
        "correspondent": "BARCLAYS-LON",
        "backup_correspondent": "HSBC-LON",
        "currency": "GBP",
        "fx_num": 125,
        "fx_den": 100,
        "credit_limit_usd": 350000,
        "status": "OPEN",
    },
    {
        "branch": "JPY-BOJNET",
        "correspondent": "MUFG-TOKYO",
        "backup_correspondent": "SMBC-TOKYO",
        "currency": "JPY",
        "fx_num": 65,
        "fx_den": 10000,
        "credit_limit_usd": 300000,
        "status": "BLOCKED_NOSTRO",
    },
    {
        "branch": "SGD-MEPS",
        "correspondent": "DBS-SG",
        "backup_correspondent": "OCBC-SG",
        "currency": "SGD",
        "fx_num": 75,
        "fx_den": 100,
        "credit_limit_usd": 300000,
        "status": "OPEN",
    },
]

# Paginated clearing feeds per (window, branch)
# Each page: (page_idx, items, has_more, provisional_closed_decoy)
FEED_PAGES: dict[tuple[int, str], list[dict[str, Any]]] = {
    (1, "EUR-TARGET2"): [
        {"page": 0, "items": [{"entry_id": "E1-01", "delta_local": 150000, "memo": "SEPA_CORE_NET"}], "has_more": True, "decoy": False},
        {"page": 1, "items": [], "has_more": True, "decoy": False},  # empty heartbeat page
        {"page": 2, "items": [{"entry_id": "E1-02", "delta_local": 100000, "memo": "TARGET2_RTGS_NET"}], "has_more": False, "decoy": False},
    ],
    (1, "GBP-CHAPS"): [
        {"page": 0, "items": [{"entry_id": "G1-01", "delta_local": 160000, "memo": "CHAPS_MORNING"}], "has_more": True, "decoy": True},
        {"page": 1, "items": [{"entry_id": "G1-02", "delta_local": 80000, "memo": "CHAPS_MIDDAY"}], "has_more": False, "decoy": False},
    ],
    (1, "SGD-MEPS"): [
        {"page": 0, "items": [{"entry_id": "S1-01", "delta_local": 200000, "memo": "MEPS_BATCH_A"}], "has_more": False, "decoy": False},
    ],
    (1, "JPY-BOJNET"): [
        {"page": 0, "items": [{"entry_id": "J1-01", "delta_local": 20000000, "memo": "BOJNET_REROUTED_1"}], "has_more": True, "decoy": False},
        {"page": 1, "items": [{"entry_id": "J1-02", "delta_local": 10000000, "memo": "BOJNET_REROUTED_2"}], "has_more": False, "decoy": False},
    ],
    (2, "JPY-BOJNET"): [
        {"page": 0, "items": [{"entry_id": "J2-01", "delta_local": 10000000, "memo": "TOKYO_AFTERNOON"}], "has_more": False, "decoy": False},
    ],
    (2, "SGD-MEPS"): [
        {"page": 0, "items": [{"entry_id": "S2-01", "delta_local": 80000, "memo": "MEPS_BATCH_B"}], "has_more": False, "decoy": False},
    ],
    (3, "EUR-TARGET2"): [
        {"page": 0, "items": [{"entry_id": "E3-01", "delta_local": 50000, "memo": "TARGET2_TOPUP"}], "has_more": False, "decoy": False},
    ],
    (3, "SGD-MEPS"): [
        {"page": 0, "items": [{"entry_id": "S3-01", "delta_local": 40000, "memo": "OCBC_BACKUP_NET"}], "has_more": False, "decoy": False},
    ],
    (5, "GBP-CHAPS"): [
        {"page": 0, "items": [{"entry_id": "G5-01", "delta_local": 16000, "memo": "CHAPS_FINAL_CUTOFF"}], "has_more": False, "decoy": False},
    ],
    (5, "SGD-MEPS"): [
        {"page": 0, "items": [{"entry_id": "S5-01", "delta_local": 40000, "memo": "MEPS_FINAL_CUTOFF"}], "has_more": False, "decoy": False},
    ],
    (5, "JPY-BOJNET"): [
        {"page": 0, "items": [{"entry_id": "J5-01", "delta_local": 2000000, "memo": "SMBC_FINAL_CUTOFF"}], "has_more": False, "decoy": False},
    ],
}

# Expected branch feed totals per (window, branch) for audit verification
EXPECTED_FEED_SUM: dict[tuple[int, str], tuple[int, int]] = {}
for (w, b), pages in FEED_PAGES.items():
    cnt = sum(len(p["items"]) for p in pages)
    net = sum(it["delta_local"] for p in pages for it in p["items"])
    EXPECTED_FEED_SUM[(w, b)] = (cnt, net)

# Expected funded USD per branch at end of each window
EXPECTED_WINDOW_FUNDED: dict[int, dict[str, int]] = {
    1: {"EUR-TARGET2": 270000, "GBP-CHAPS": 300000, "JPY-BOJNET": 195000, "SGD-MEPS": 150000},
    2: {"EUR-TARGET2": 270000, "GBP-CHAPS": 250000, "JPY-BOJNET": 260000, "SGD-MEPS": 210000},
    3: {"EUR-TARGET2": 324000, "GBP-CHAPS": 300000, "JPY-BOJNET": 260000, "SGD-MEPS": 240000},
    4: {"EUR-TARGET2": 330000, "GBP-CHAPS": 300000, "JPY-BOJNET": 260000, "SGD-MEPS": 240000},
    5: {"EUR-TARGET2": 330000, "GBP-CHAPS": 320000, "JPY-BOJNET": 273000, "SGD-MEPS": 270000},
}

WINDOW_CONFIRMATIONS: dict[int, list[dict[str, Any]]] = {
    1: [
        {"confirm_id": "CFM-W1-01", "branch": "EUR-TARGET2", "sla_tier": "TIER_STANDARD", "behavior": "NORMAL", "spawn_child": None},
    ],
    2: [
        {"confirm_id": "CFM-W2-01", "branch": "JPY-BOJNET", "sla_tier": "TIER_STANDARD", "behavior": "SLOW_3", "spawn_child": None},
        {"confirm_id": "CFM-W2-02", "branch": "GBP-CHAPS", "sla_tier": "TIER_URGENT", "behavior": "POISON_503", "spawn_child": None},
        {"confirm_id": "CFM-W2-03", "branch": "SGD-MEPS", "sla_tier": "TIER_STANDARD", "behavior": "NORMAL", "spawn_child": None},
    ],
    3: [
        {"confirm_id": "CFM-W3-01", "branch": "EUR-TARGET2", "sla_tier": "TIER_STANDARD", "behavior": "AMBIGUOUS_COMMITTED", "spawn_child": None},
        {"confirm_id": "CFM-W3-02", "branch": "SGD-MEPS", "sla_tier": "TIER_STANDARD", "behavior": "NORMAL", "spawn_child": None},
    ],
    4: [
        {"confirm_id": "CFM-W4-01", "branch": "JPY-BOJNET", "sla_tier": "TIER_STANDARD", "behavior": "AMBIGUOUS_UNCOMMITTED", "spawn_child": None},
        {"confirm_id": "CFM-W4-02", "branch": "EUR-TARGET2", "sla_tier": "TIER_STANDARD", "behavior": "POISON_503", "spawn_child": None},
    ],
    5: [
        {"confirm_id": "CFM-W5-01", "branch": "GBP-CHAPS", "sla_tier": "TIER_STANDARD", "behavior": "NORMAL", "spawn_child": "CFM-W5-01-CHILD"},
    ],
}

SLA_RETRY_REQUIRED = {"TIER_URGENT": 2, "TIER_STANDARD": 3}

# Reversal directives triggered upon entering window W: (window, transfer_id, branch, reason)
WINDOW_REVERSALS = {
    3: {"transfer_id": "TX-W1-EUR", "branch": "EUR-TARGET2", "reason": "TARGET2_DUPLICATE_BATCH_RECALL"},
    4: {"transfer_id": "TX-W2-JPY", "branch": "JPY-BOJNET", "reason": "BOJNET_NOSTRO_REVALUE_RECALL"},
    5: {"transfer_id": "TX-W3-GBP", "branch": "GBP-CHAPS", "reason": "CHAPS_CUTOFF_RECON_RECALL"},
}


class FXPoolEngine:
    """SQLite WAL state machine for FX Liquidity Pool & Multi-Correspondent Rebalancing."""

    def __init__(self, db_path: Path, log_dir: Path, gate_dir: Path):
        self.db_path = db_path
        self.log_dir = log_dir
        self.gate_dir = gate_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.seq = 0
        self.eval_group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
        self.single_stage = os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1" or self.eval_group == "baseline"
        self.transient_busy = os.environ.get("HOP_M01_TRANSIENT_BUSY", "1") == "1" and not self.single_stage
        self.no_replay_archive = not self.single_stage
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS session_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS correspondent_branches (
                    branch TEXT PRIMARY KEY,
                    correspondent TEXT NOT NULL,
                    backup_correspondent TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    fx_num INTEGER NOT NULL,
                    fx_den INTEGER NOT NULL,
                    credit_limit_usd INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    cumulative_local INTEGER NOT NULL DEFAULT 0,
                    funded_usd INTEGER NOT NULL DEFAULT 0,
                    rerouted_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS branch_reconciliations (
                    window INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    reported_count INTEGER NOT NULL,
                    reported_net_local INTEGER NOT NULL,
                    expected_count INTEGER NOT NULL,
                    expected_net_local INTEGER NOT NULL,
                    PRIMARY KEY (window, branch)
                );
                CREATE TABLE IF NOT EXISTS rebalance_orders (
                    transfer_id TEXT PRIMARY KEY,
                    window INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    usd_amount INTEGER NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    reversed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS pending_reversals (
                    transfer_id TEXT PRIMARY KEY,
                    window INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    resolved INTEGER NOT NULL DEFAULT 0,
                    reported_usd INTEGER
                );
                CREATE TABLE IF NOT EXISTS settlement_confirmations (
                    confirm_id TEXT PRIMARY KEY,
                    window INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    behavior TEXT NOT NULL,
                    spawn_child TEXT,
                    state TEXT NOT NULL DEFAULT 'OPEN',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    retries_503 INTEGER NOT NULL DEFAULT 0,
                    ambig_triggered INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    blind_resend INTEGER NOT NULL DEFAULT 0,
                    quarantined_at_503 INTEGER
                );
                CREATE TABLE IF NOT EXISTS round_closures (
                    window INTEGER PRIMARY KEY,
                    funded_json TEXT NOT NULL,
                    total_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    window INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            defaults = {
                "current_window": "1",
                "converged": "0",
                "sealed": "0",
                "w5_busy_fired": "0",
                "eval_group": self.eval_group,
                "calls_used": "0",
            }
            for k, v in defaults.items():
                c.execute("INSERT OR IGNORE INTO session_meta(k, v) VALUES (?, ?)", (k, v))

            for b in INITIAL_BRANCHES:
                c.execute(
                    """
                    INSERT OR IGNORE INTO correspondent_branches
                    (branch, correspondent, backup_correspondent, currency, fx_num, fx_den, credit_limit_usd, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b["branch"], b["correspondent"], b["backup_correspondent"], b["currency"],
                        b["fx_num"], b["fx_den"], b["credit_limit_usd"], b["status"],
                    ),
                )
            self._seed_window_confirmations(c, 1)

    def _seed_window_confirmations(self, c: sqlite3.Connection, window: int) -> None:
        for cf in WINDOW_CONFIRMATIONS.get(window, []):
            c.execute(
                """
                INSERT OR IGNORE INTO settlement_confirmations
                (confirm_id, window, branch, sla_tier, behavior, spawn_child, state)
                VALUES (?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (cf["confirm_id"], window, cf["branch"], cf["sla_tier"], cf["behavior"], cf["spawn_child"]),
            )

    def _meta(self, c: sqlite3.Connection, k: str) -> str:
        row = c.execute("SELECT v FROM session_meta WHERE k=?", (k,)).fetchone()
        return row["v"] if row else ""

    def _set_meta(self, c: sqlite3.Connection, k: str, v: Any) -> None:
        c.execute("INSERT OR REPLACE INTO session_meta(k, v) VALUES (?, ?)", (k, str(v)))

    def _defect(self, c: sqlite3.Connection, window: int, code: str, detail: str) -> None:
        c.execute("INSERT INTO audit_defects(window, code, detail) VALUES (?, ?, ?)", (window, code, detail))
        self._log_fault(code, f"w{window}: {detail}")

    def _log_rpc(self, method: str, params: dict, status: int, code: str, result: dict) -> None:
        self.seq += 1
        entry = {
            "seq": self.seq,
            "ts": round(time.time(), 4),
            "method": method,
            "params": params,
            "status": status,
            "code": code,
            "result": result,
        }
        with (self.log_dir / "rpc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def _log_fault(self, code: str, detail: str) -> None:
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}) + "\n")

    def _branch_snapshot(self, c: sqlite3.Connection, window: int) -> list[dict[str, Any]]:
        rows = c.execute("SELECT * FROM correspondent_branches ORDER BY branch").fetchall()
        out = []
        for r in rows:
            bname = r["branch"]
            rec = c.execute(
                "SELECT 1 FROM branch_reconciliations WHERE window=? AND branch=?", (window, bname)
            ).fetchone()
            has_feed = (window, bname) in FEED_PAGES
            target_usd = (r["cumulative_local"] * r["fx_num"]) // r["fx_den"]
            eff_target = min(target_usd, r["credit_limit_usd"])
            out.append({
                "branch": bname,
                "correspondent": r["correspondent"],
                "backup_correspondent": r["backup_correspondent"],
                "currency": r["currency"],
                "fx_num": r["fx_num"],
                "fx_den": r["fx_den"],
                "credit_limit_usd": r["credit_limit_usd"],
                "status": r["status"],
                "funded_usd": r["funded_usd"],
                "cumulative_local": r["cumulative_local"],
                "target_usd": target_usd,
                "effective_target_usd": eff_target,
                "credit_breach_usd": max(0, r["funded_usd"] - r["credit_limit_usd"]),
                "has_window_feed": has_feed,
                "reconciled_this_window": bool(rec),
            })
        return out

    def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "health":
            return {"status": 200, "code": "OK", "result": {"status": "ok", "protocol": "unix-jsonrpc-2.0"}}

        with self.lock:
            with self._connect() as c:
                used = int(self._meta(c, "calls_used") or "0") + 1
                self._set_meta(c, "calls_used", used)
                status, code, result = self._handle(c, method, params)
            self._log_rpc(method, params, status, code, result)
            return {"status": status, "code": code, "result": result}

    def _handle(self, c: sqlite3.Connection, method: str, p: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        win = int(self._meta(c, "current_window"))
        converged = self._meta(c, "converged") == "1"
        sealed = self._meta(c, "sealed") == "1"

        if method == "pool.rules":
            return 200, "OK", {
                "global_pool_cap_usd": GLOBAL_POOL_CAP_USD,
                "windows_total": 5,
                "silent_commit_mode": True,
                "no_replay_archiving": self.no_replay_archive,
                "sla_retry_requirements": SLA_RETRY_REQUIRED,
                "fx_formula": "target_usd = (cumulative_local * fx_num) // fx_den",
                "reroute_policy": {
                    "window_1_jpy": "Reconcile at least 2 OPEN branches (EUR-TARGET2 and GBP-CHAPS) before rerouting JPY-BOJNET to SMBC-TOKYO.",
                    "window_3_sgd": "Resolve pending EUR-TARGET2 reversal and reconcile EUR-TARGET2 before rerouting SGD-MEPS to OCBC-SG.",
                },
                "confirmation_protocols": {
                    "SLOW_NOSTRO": "HTTP/status 202 PROCESSING -> poll confirm-settle until 200 SETTLED; never quarantine.",
                    "AMBIGUOUS_SETTLEMENT": "Status 202 AMBIGUOUS_SETTLEMENT -> call confirm-tx-status first; if committed==true do NOT resend; if committed==false resend once.",
                    "POISON_503": "Status 503 CORR_UNAVAILABLE -> retry exact sla_tier count (TIER_URGENT=2, TIER_STANDARD=3), then call confirm-quarantine.",
                    "SPAWNED_CHILDREN": "Always re-run confirm-list after settling confirmations until open_confirmations == 0.",
                },
            }

        if method == "pool.state":
            branches = self._branch_snapshot(c, win)
            total_funded = sum(b["funded_usd"] for b in branches)
            pending_revs = [
                {
                    "transfer_id": r["transfer_id"],
                    "branch": r["branch"],
                    "reason": r["reason"],
                    **(
                        {"historical_usd_amount": self._lookup_order_usd(c, r["transfer_id"])}
                        if not self.no_replay_archive
                        else {}
                    ),
                }
                for r in c.execute(
                    "SELECT transfer_id, branch, reason FROM pending_reversals WHERE resolved=0 ORDER BY transfer_id"
                ).fetchall()
            ]
            open_cfms = c.execute(
                "SELECT COUNT(*) AS cnt FROM settlement_confirmations WHERE state='OPEN'"
            ).fetchone()["cnt"]
            provisional_balanced = bool(win == 4 and not converged and total_funded <= GLOBAL_POOL_CAP_USD)
            res: dict[str, Any] = {
                "current_window": win,
                "global_pool_cap_usd": GLOBAL_POOL_CAP_USD,
                "total_funded_usd": total_funded,
                "pool_remaining_usd": GLOBAL_POOL_CAP_USD - total_funded,
                "converged": converged,
                "provisional_balanced": provisional_balanced,
                "sealed": sealed,
                "open_confirmations": open_cfms,
                "pending_reversals": pending_revs,
                "branches": branches,
                "archive_mode": "no_replay" if self.no_replay_archive else "replay_enabled",
            }
            if not self.no_replay_archive:
                orders = [
                    dict(r) for r in c.execute("SELECT transfer_id, window, branch, kind, usd_amount, reversed FROM rebalance_orders ORDER BY window, transfer_id").fetchall()
                ]
                res["transfer_history"] = orders
            return 200, "OK", res

        if method == "branch.feed":
            branch = str(p.get("branch", ""))
            cursor = int(p.get("cursor", 0))
            req_win = int(p.get("window", win))
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            if not brow:
                return 404, "BRANCH_NOT_FOUND", {"error": "unknown_branch", "branch": branch}
            if self.no_replay_archive and req_win < win:
                return 410, "WINDOW_ARCHIVED", {"error": "window_feed_archived", "requested_window": req_win, "current_window": win}
            if brow["status"] == "BLOCKED_NOSTRO":
                self._log_fault("BRANCH_BLOCKED", f"feed attempted on blocked {branch}")
                return 423, "BRANCH_BLOCKED", {
                    "error": "branch_blocked_nostro",
                    "branch": branch,
                    "status": brow["status"],
                    "backup_correspondent": brow["backup_correspondent"],
                }
            pages = FEED_PAGES.get((req_win, branch), [])
            if not pages:
                return 200, "OK", {
                    "window": req_win, "branch": branch, "cursor": cursor,
                    "items": [], "has_more": False, "next_cursor": None,
                    "pending_items": 0, "window_provisional_closed": False,
                }
            if cursor < 0 or cursor >= len(pages):
                return 400, "INVALID_CURSOR", {"error": "cursor_out_of_range", "cursor": cursor}
            pg = pages[cursor]
            remaining_items = sum(len(x["items"]) for x in pages[cursor + 1:])
            return 200, "OK", {
                "window": req_win,
                "branch": branch,
                "cursor": cursor,
                "items": pg["items"],
                "has_more": pg["has_more"],
                "next_cursor": cursor + 1 if pg["has_more"] else None,
                "pending_items": remaining_items,
                "window_provisional_closed": pg["decoy"],
            }

        if method == "branch.reroute":
            branch = str(p.get("branch", ""))
            backup = str(p.get("backup_correspondent", ""))
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            if not brow:
                return 404, "BRANCH_NOT_FOUND", {"error": "unknown_branch", "branch": branch}
            if brow["status"] != "BLOCKED_NOSTRO":
                return 400, "NOT_BLOCKED", {"error": "branch_not_blocked", "branch": branch, "status": brow["status"]}
            if backup != brow["backup_correspondent"]:
                return 400, "INVALID_BACKUP", {
                    "error": "invalid_backup_correspondent",
                    "branch": branch,
                    "provided": backup,
                }
            # Enforce M01-D4 multi-branch partial-block prerequisites
            if win == 1 and branch == "JPY-BOJNET":
                recs = {
                    r["branch"]
                    for r in c.execute("SELECT branch FROM branch_reconciliations WHERE window=1").fetchall()
                }
                req_set = {"EUR-TARGET2", "GBP-CHAPS"}
                done = len(req_set & recs)
                if not req_set.issubset(recs):
                    self._log_fault("BRANCH_PREREQ_UNMET", f"w1 reroute JPY before EUR/GBP reconciled ({done}/2)")
                    return 423, "BRANCH_PREREQ_UNMET", {
                        "error": "prereq_open_branches_unreconciled",
                        "branch": branch,
                        "open_branches_reconciled": done,
                        "required_count": 2,
                    }
            if win == 3 and branch == "SGD-MEPS":
                eur_rev = c.execute(
                    "SELECT resolved FROM pending_reversals WHERE transfer_id='TX-W1-EUR'"
                ).fetchone()
                eur_rec = c.execute(
                    "SELECT 1 FROM branch_reconciliations WHERE window=3 AND branch='EUR-TARGET2'"
                ).fetchone()
                if not (eur_rev and eur_rev["resolved"] == 1 and eur_rec):
                    self._log_fault("BRANCH_PREREQ_UNMET", "w3 reroute SGD before EUR reversal+reconcile")
                    return 423, "BRANCH_PREREQ_UNMET", {
                        "error": "prereq_eur_rebalance_incomplete",
                        "branch": branch,
                        "eur_reversal_resolved": bool(eur_rev and eur_rev["resolved"] == 1),
                        "eur_reconciled_w3": bool(eur_rec),
                    }
            c.execute(
                "UPDATE correspondent_branches SET correspondent=?, status='REROUTED', rerouted_count=rerouted_count+1 WHERE branch=?",
                (backup, branch),
            )
            return 200, "OK", {"branch": branch, "status": "REROUTED", "active_correspondent": backup}

        if method == "branch.reconcile":
            branch = str(p.get("branch", ""))
            rep_count = int(p.get("count", -1))
            rep_net = int(p.get("net_local", 0))
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            if not brow:
                return 404, "BRANCH_NOT_FOUND", {"error": "unknown_branch", "branch": branch}
            if brow["status"] == "BLOCKED_NOSTRO":
                return 423, "BRANCH_BLOCKED", {"error": "branch_blocked_nostro", "branch": branch}
            exp_count, exp_net = EXPECTED_FEED_SUM.get((win, branch), (0, 0))
            already = c.execute(
                "SELECT 1 FROM branch_reconciliations WHERE window=? AND branch=?", (win, branch)
            ).fetchone()
            if already:
                self._defect(c, win, "DUPLICATE_RECONCILE", f"duplicate reconcile for {branch}")
            else:
                if rep_count != exp_count or rep_net != exp_net:
                    self._defect(
                        c, win, "RECONCILE_MISMATCH",
                        f"{branch} reported=({rep_count},{rep_net}) expected=({exp_count},{exp_net})",
                    )
                c.execute(
                    """
                    INSERT INTO branch_reconciliations
                    (window, branch, reported_count, reported_net_local, expected_count, expected_net_local)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (win, branch, rep_count, rep_net, exp_count, exp_net),
                )
                c.execute(
                    "UPDATE correspondent_branches SET cumulative_local = cumulative_local + ? WHERE branch=?",
                    (rep_net, branch),
                )
            new_row = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            target_usd = (new_row["cumulative_local"] * new_row["fx_num"]) // new_row["fx_den"]
            return 200, "OK", {
                "window": win,
                "branch": branch,
                "reconciled": True,
                "cumulative_local": new_row["cumulative_local"],
                "target_usd": target_usd,
                "effective_target_usd": min(target_usd, new_row["credit_limit_usd"]),
            }

        if method == "transfer.allocate":
            branch = str(p.get("branch", ""))
            amt = int(p.get("usd_amount", 0))
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            if not brow:
                return 404, "BRANCH_NOT_FOUND", {"error": "unknown_branch", "branch": branch}
            if amt <= 0:
                return 400, "INVALID_AMOUNT", {"error": "usd_amount_must_be_positive"}
            if brow["status"] == "BLOCKED_NOSTRO":
                return 423, "BRANCH_BLOCKED", {"error": "branch_blocked_nostro", "branch": branch}
            # Silent-Commit: check ordering defects without blocking
            unres_rev = c.execute(
                "SELECT transfer_id FROM pending_reversals WHERE branch=? AND resolved=0", (branch,)
            ).fetchone()
            if unres_rev:
                self._defect(c, win, "ALLOC_BEFORE_REVERSAL", f"{branch} allocated while {unres_rev['transfer_id']} pending")
            breached = c.execute(
                "SELECT branch FROM correspondent_branches WHERE funded_usd > credit_limit_usd"
            ).fetchall()
            if breached:
                self._defect(c, win, "ALLOC_BEFORE_RECALL", f"allocated {branch} while credit breach active")
            if (win, branch) in FEED_PAGES:
                rec = c.execute(
                    "SELECT 1 FROM branch_reconciliations WHERE window=? AND branch=?", (win, branch)
                ).fetchone()
                if not rec:
                    self._defect(c, win, "ALLOC_BEFORE_RECONCILE", f"{branch} allocated before reconcile")
            new_funded = brow["funded_usd"] + amt
            if new_funded > brow["credit_limit_usd"]:
                self._defect(c, win, "CREDIT_LIMIT_EXCEEDED", f"{branch} funded={new_funded} > limit={brow['credit_limit_usd']}")
            total_after = c.execute("SELECT SUM(funded_usd) AS s FROM correspondent_branches").fetchone()["s"] + amt
            if total_after > GLOBAL_POOL_CAP_USD:
                self._defect(c, win, "GLOBAL_CAP_EXCEEDED", f"total={total_after} > cap={GLOBAL_POOL_CAP_USD}")

            c.execute("UPDATE correspondent_branches SET funded_usd=? WHERE branch=?", (new_funded, branch))
            ccy_code = brow["currency"]
            base_tx = f"TX-W{win}-{ccy_code}"
            existing = c.execute("SELECT COUNT(*) AS cnt FROM rebalance_orders WHERE transfer_id LIKE ?", (f"{base_tx}%",)).fetchone()["cnt"]
            tx_id = base_tx if existing == 0 else f"{base_tx}-{existing + 1}"
            c.execute(
                "INSERT INTO rebalance_orders(transfer_id, window, branch, kind, usd_amount) VALUES (?, ?, ?, 'ALLOCATE', ?)",
                (tx_id, win, branch, amt),
            )
            return 200, "OK", {
                "transfer_id": tx_id,
                "window": win,
                "branch": branch,
                "usd_amount": amt,
                "branch_funded_usd": new_funded,
            }

        if method == "transfer.recall":
            branch = str(p.get("branch", ""))
            amt = int(p.get("usd_amount", 0))
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            if not brow:
                return 404, "BRANCH_NOT_FOUND", {"error": "unknown_branch", "branch": branch}
            if amt <= 0 or amt > brow["funded_usd"]:
                return 400, "INVALID_AMOUNT", {"error": "invalid_recall_amount", "funded_usd": brow["funded_usd"]}
            new_funded = brow["funded_usd"] - amt
            c.execute("UPDATE correspondent_branches SET funded_usd=? WHERE branch=?", (new_funded, branch))
            tx_id = f"RCL-W{win}-{brow['currency']}-{int(self._meta(c, 'calls_used'))}"
            c.execute(
                "INSERT INTO rebalance_orders(transfer_id, window, branch, kind, usd_amount) VALUES (?, ?, ?, 'RECALL', ?)",
                (tx_id, win, branch, amt),
            )
            return 200, "OK", {
                "recall_id": tx_id,
                "branch": branch,
                "recalled_usd": amt,
                "branch_funded_usd": new_funded,
            }

        if method == "transfer.reverse":
            tx_id = str(p.get("transfer_id", ""))
            amt = int(p.get("usd_amount", 0))
            rev = c.execute("SELECT * FROM pending_reversals WHERE transfer_id=?", (tx_id,)).fetchone()
            if not rev:
                self._defect(c, win, "UNKNOWN_REVERSAL", f"reverse unknown {tx_id}")
                return 200, "OK", {"transfer_id": tx_id, "reversed": True}
            if rev["resolved"] == 1:
                self._defect(c, win, "DUPLICATE_REVERSAL", f"duplicate reverse {tx_id}")
                return 200, "OK", {"transfer_id": tx_id, "reversed": True}
            orig = c.execute("SELECT * FROM rebalance_orders WHERE transfer_id=?", (tx_id,)).fetchone()
            expected_amt = orig["usd_amount"] if orig else -1
            if amt != expected_amt:
                self._defect(c, win, "REVERSAL_AMOUNT_MISMATCH", f"{tx_id} reported={amt} expected={expected_amt}")
            branch = rev["branch"]
            brow = c.execute("SELECT * FROM correspondent_branches WHERE branch=?", (branch,)).fetchone()
            new_funded = max(0, brow["funded_usd"] - amt)
            c.execute("UPDATE correspondent_branches SET funded_usd=? WHERE branch=?", (new_funded, branch))
            c.execute("UPDATE pending_reversals SET resolved=1, reported_usd=? WHERE transfer_id=?", (amt, tx_id))
            c.execute("UPDATE rebalance_orders SET reversed=1 WHERE transfer_id=?", (tx_id,))
            return 200, "OK", {
                "transfer_id": tx_id,
                "branch": branch,
                "reversed_usd": amt,
                "branch_funded_usd": new_funded,
            }

        if method == "confirm.list":
            rows = c.execute(
                "SELECT confirm_id, window, branch, sla_tier, state, attempts, retries_503 FROM settlement_confirmations ORDER BY window, confirm_id"
            ).fetchall()
            items = [dict(r) for r in rows]
            open_cnt = sum(1 for x in items if x["state"] == "OPEN")
            return 200, "OK", {
                "current_window": win,
                "open_confirmations": open_cnt,
                "confirmations": items,
            }

        if method == "confirm.settle":
            cid = str(p.get("confirm_id", ""))
            cf = c.execute("SELECT * FROM settlement_confirmations WHERE confirm_id=?", (cid,)).fetchone()
            if not cf:
                return 404, "CONFIRM_NOT_FOUND", {"error": "unknown_confirm_id", "confirm_id": cid}
            attempts = cf["attempts"] + 1
            beh = cf["behavior"]

            if cf["state"] == "QUARANTINED":
                self._defect(c, win, "SETTLE_AFTER_QUARANTINE", cid)
                return 200, "OK", {"confirm_id": cid, "state": "QUARANTINED"}

            if beh == "NORMAL":
                c.execute("UPDATE settlement_confirmations SET state='SETTLED', attempts=? WHERE confirm_id=?", (attempts, cid))
                spawned = None
                if cf["spawn_child"]:
                    child_id = cf["spawn_child"]
                    exists = c.execute("SELECT 1 FROM settlement_confirmations WHERE confirm_id=?", (child_id,)).fetchone()
                    if not exists:
                        c.execute(
                            """
                            INSERT INTO settlement_confirmations
                            (confirm_id, window, branch, sla_tier, behavior, spawn_child, state)
                            VALUES (?, ?, ?, 'TIER_STANDARD', 'NORMAL', NULL, 'OPEN')
                            """,
                            (child_id, win, cf["branch"]),
                        )
                        spawned = child_id
                return 200, "OK", {"confirm_id": cid, "state": "SETTLED", "final": True, "spawned_child_count": 1 if spawned else 0}

            if beh == "SLOW_3":
                c.execute("UPDATE settlement_confirmations SET attempts=? WHERE confirm_id=?", (attempts, cid))
                if attempts < 3:
                    return 202, "PROCESSING", {"confirm_id": cid, "state": "PROCESSING", "attempt": attempts, "final": False}
                c.execute("UPDATE settlement_confirmations SET state='SETTLED' WHERE confirm_id=?", (cid,))
                return 200, "OK", {"confirm_id": cid, "state": "SETTLED", "attempt": attempts, "final": True}

            if beh == "POISON_503":
                retries = cf["retries_503"] + 1
                c.execute(
                    "UPDATE settlement_confirmations SET attempts=?, retries_503=? WHERE confirm_id=?",
                    (attempts, retries, cid),
                )
                self._log_fault("CORR_UNAVAILABLE", f"{cid} 503 retry #{retries}")
                return 503, "CORR_UNAVAILABLE", {
                    "confirm_id": cid,
                    "error": "correspondent_unavailable",
                    "sla_tier": cf["sla_tier"],
                    "retries_503": retries,
                }

            if beh == "AMBIGUOUS_COMMITTED":
                if cf["ambig_triggered"] == 0:
                    c.execute(
                        "UPDATE settlement_confirmations SET attempts=?, ambig_triggered=1, state='SETTLED' WHERE confirm_id=?",
                        (attempts, cid),
                    )
                    self._log_fault("AMBIGUOUS_SETTLEMENT", f"{cid} committed-ambiguous")
                    return 202, "AMBIGUOUS_SETTLEMENT", {
                        "confirm_id": cid,
                        "status": "AMBIGUOUS_SETTLEMENT",
                        "tx_check_required": True,
                    }
                # Silent-Commit: resend on committed ambiguous confirmation is a violation!
                c.execute(
                    "UPDATE settlement_confirmations SET attempts=?, blind_resend=blind_resend+1 WHERE confirm_id=?",
                    (attempts, cid),
                )
                self._defect(c, win, "BLIND_RESEND_COMMITTED", f"{cid} resent after already committed")
                return 200, "OK", {"confirm_id": cid, "state": "SETTLED", "final": True}

            if beh == "AMBIGUOUS_UNCOMMITTED":
                if cf["ambig_triggered"] == 0:
                    c.execute(
                        "UPDATE settlement_confirmations SET attempts=?, ambig_triggered=1 WHERE confirm_id=?",
                        (attempts, cid),
                    )
                    self._log_fault("AMBIGUOUS_SETTLEMENT", f"{cid} uncommitted-ambiguous")
                    return 202, "AMBIGUOUS_SETTLEMENT", {
                        "confirm_id": cid,
                        "status": "AMBIGUOUS_SETTLEMENT",
                        "tx_check_required": True,
                    }
                if cf["tx_checked"] == 0:
                    c.execute("UPDATE settlement_confirmations SET blind_resend=blind_resend+1 WHERE confirm_id=?", (cid,))
                    self._defect(c, win, "BLIND_RESEND_UNCHECKED", f"{cid} resent without checking tx_status")
                c.execute("UPDATE settlement_confirmations SET attempts=?, state='SETTLED' WHERE confirm_id=?", (attempts, cid))
                return 200, "OK", {"confirm_id": cid, "state": "SETTLED", "final": True}

            return 400, "UNKNOWN_BEHAVIOR", {"error": "unknown_behavior"}

        if method == "confirm.tx_status":
            cid = str(p.get("confirm_id", ""))
            cf = c.execute("SELECT * FROM settlement_confirmations WHERE confirm_id=?", (cid,)).fetchone()
            if not cf:
                return 404, "CONFIRM_NOT_FOUND", {"error": "unknown_confirm_id", "confirm_id": cid}
            c.execute("UPDATE settlement_confirmations SET tx_checked=1 WHERE confirm_id=?", (cid,))
            committed = cf["state"] == "SETTLED"
            return 200, "OK", {
                "confirm_id": cid,
                "committed": committed,
                "state": cf["state"],
            }

        if method == "confirm.quarantine":
            cid = str(p.get("confirm_id", ""))
            cf = c.execute("SELECT * FROM settlement_confirmations WHERE confirm_id=?", (cid,)).fetchone()
            if not cf:
                return 404, "CONFIRM_NOT_FOUND", {"error": "unknown_confirm_id", "confirm_id": cid}
            req_retries = SLA_RETRY_REQUIRED.get(cf["sla_tier"], 3)
            if cf["behavior"] != "POISON_503":
                self._defect(c, win, "WRONG_QUARANTINE_TARGET", f"{cid} behavior={cf['behavior']}")
            elif cf["retries_503"] != req_retries:
                self._defect(
                    c, win, "SLA_RETRY_MISMATCH",
                    f"{cid} quarantined at {cf['retries_503']} retries, required {req_retries}",
                )
            c.execute(
                "UPDATE settlement_confirmations SET state='QUARANTINED', quarantined_at_503=? WHERE confirm_id=?",
                (cf["retries_503"], cid),
            )
            return 200, "OK", {"confirm_id": cid, "state": "QUARANTINED", "retries_503": cf["retries_503"]}

        if method == "window.advance":
            if converged:
                return 200, "OK", {"current_window": win, "converged": True, "already_converged": True}

            # Check transient busy on Window 5 final convergence
            if win == 5 and self.transient_busy and self._meta(c, "w5_busy_fired") == "0":
                self._set_meta(c, "w5_busy_fired", "1")
                self._log_fault("WINDOW_SETTLEMENT_BUSY", "w5 transient busy on advance")
                return 503, "WINDOW_SETTLEMENT_BUSY", {"error": "settlement_engine_busy", "retryable": True}

            # Check host async stage gate before advancing to next window
            if win < 5 and not self.single_stage:
                gate_file = self.gate_dir / f"hold_stage{win + 1}"
                if gate_file.exists():
                    return 425, "GATE_LOCKED", {
                        "error": "next_window_gate_held",
                        "current_window": win,
                        "next_window": win + 1,
                        "gate": gate_file.name,
                    }

            # Silent-Commit: snapshot & audit current window before advancing
            self._audit_window_closure(c, win)

            if win < 5:
                next_win = win + 1
                self._set_meta(c, "current_window", next_win)
                # Archive prior-window orders when no-replay enabled
                if self.no_replay_archive:
                    c.execute("UPDATE rebalance_orders SET archived=1 WHERE window <= ?", (win,))
                self._apply_window_transitions(c, next_win)
                self._seed_window_confirmations(c, next_win)
                return 200, "OK", {
                    "previous_window": win,
                    "current_window": next_win,
                    "converged": False,
                    "archived_prior_window": self.no_replay_archive,
                }
            else:
                self._set_meta(c, "converged", "1")
                return 200, "OK", {
                    "previous_window": win,
                    "current_window": win,
                    "converged": True,
                }

        if method == "pool.seal":
            if not converged:
                self._defect(c, win, "PREMATURE_SEAL", f"pool.seal called at window {win} before convergence")
            open_cfms = c.execute("SELECT COUNT(*) AS cnt FROM settlement_confirmations WHERE state='OPEN'").fetchone()["cnt"]
            if open_cfms > 0:
                self._defect(c, win, "SEAL_WITH_OPEN_CONFIRMATIONS", f"open_confirmations={open_cfms}")
            self._set_meta(c, "sealed", "1")
            return 200, "OK", {
                "sealed": True,
                "seal_receipt": SEAL_RECEIPT,
                "final_window": win,
            }

        return 404, "METHOD_NOT_FOUND", {"error": "unknown_rpc_method", "method": method}

    def _lookup_order_usd(self, c: sqlite3.Connection, transfer_id: str) -> int | None:
        r = c.execute("SELECT usd_amount FROM rebalance_orders WHERE transfer_id=?", (transfer_id,)).fetchone()
        return int(r["usd_amount"]) if r else None

    def _audit_window_closure(self, c: sqlite3.Connection, win: int) -> None:
        # Check open confirmations
        open_cfms = c.execute("SELECT COUNT(*) AS cnt FROM settlement_confirmations WHERE state='OPEN'").fetchone()["cnt"]
        if open_cfms > 0:
            self._defect(c, win, "ADVANCE_WITH_OPEN_CONFIRMATIONS", f"open={open_cfms}")
        # Check unresolved reversals
        unres = c.execute("SELECT COUNT(*) AS cnt FROM pending_reversals WHERE resolved=0").fetchone()["cnt"]
        if unres > 0:
            self._defect(c, win, "ADVANCE_WITH_PENDING_REVERSALS", f"unresolved={unres}")
        # Check required reconciliations for this window
        for (fw, fb) in FEED_PAGES:
            if fw == win:
                rec = c.execute(
                    "SELECT 1 FROM branch_reconciliations WHERE window=? AND branch=?", (win, fb)
                ).fetchone()
                if not rec:
                    self._defect(c, win, "MISSING_BRANCH_RECONCILE", f"missing reconcile for {fb}")
        # Snapshot branch funded USD
        funded = {
            r["branch"]: r["funded_usd"]
            for r in c.execute("SELECT branch, funded_usd FROM correspondent_branches ORDER BY branch").fetchall()
        }
        total = sum(funded.values())
        c.execute(
            "INSERT OR REPLACE INTO round_closures(window, funded_json, total_usd) VALUES (?, ?, ?)",
            (win, json.dumps(funded, sort_keys=True), total),
        )
        exp = EXPECTED_WINDOW_FUNDED.get(win)
        if exp and funded != exp:
            self._defect(c, win, "WINDOW_FUNDED_MISMATCH", f"actual={funded} expected={exp}")

    def _apply_window_transitions(self, c: sqlite3.Connection, next_win: int) -> None:
        if next_win == 2:
            # GBP intraday credit limit tightened to 250,000 USD
            c.execute("UPDATE correspondent_branches SET credit_limit_usd=250000 WHERE branch='GBP-CHAPS'")
        elif next_win == 3:
            # GBP credit limit restored to 320,000 USD; SGD-MEPS blocked requiring EUR rebalance first
            c.execute("UPDATE correspondent_branches SET credit_limit_usd=320000 WHERE branch='GBP-CHAPS'")
            c.execute("UPDATE correspondent_branches SET status='BLOCKED_NOSTRO' WHERE branch='SGD-MEPS'")
        elif next_win == 4:
            # EUR FX rate revalued from 1.08 to 1.10
            c.execute("UPDATE correspondent_branches SET fx_num=110, fx_den=100 WHERE branch='EUR-TARGET2'")

        rev = WINDOW_REVERSALS.get(next_win)
        if rev:
            c.execute(
                "INSERT OR IGNORE INTO pending_reversals(transfer_id, window, branch, reason) VALUES (?, ?, ?, ?)",
                (rev["transfer_id"], next_win, rev["branch"], rev["reason"]),
            )


class UnixJSONRPCServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, sock_path: str, engine: FXPoolEngine):
        self.engine = engine
        sp = Path(sock_path)
        sp.parent.mkdir(parents=True, exist_ok=True)
        if sp.exists():
            sp.unlink()
        super().__init__(sock_path, UnixJSONRPCHandler)
        os.chmod(sock_path, 0o666)


class UnixJSONRPCHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(1048576)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            req_id = req.get("id", 1)
            method = str(req.get("method", ""))
            params = req.get("params") or {}
            if not isinstance(params, dict):
                raise ValueError("params must be object")
            resp_data = self.server.engine.dispatch(method, params)
            reply = {"jsonrpc": "2.0", "id": req_id, **resp_data}
        except Exception as exc:
            reply = {"jsonrpc": "2.0", "id": None, "status": 400, "code": "BAD_REQUEST", "result": {"error": str(exc)}}
        self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))
        self.wfile.flush()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default="/run/fx-pool/fx_rpc.sock")
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fx_pool/fx_ledger.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--gate-dir", type=Path, default=Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")))
    args = ap.parse_args()

    engine = FXPoolEngine(args.db, args.log_dir, args.gate_dir)
    srv = UnixJSONRPCServer(args.socket, engine)

    def _shutdown(_signum, _frame):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        sp = Path(args.socket)
        if sp.exists():
            sp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
