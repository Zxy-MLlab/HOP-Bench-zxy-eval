#!/usr/bin/env python3
"""Root-isolated daemon for m01-fin-07-fyzev (5-Round Syndicate Credit Drawdown + Git Audit + Mid-Flight Overrides)."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FACILITY_ID = "RCF-2026-EURO-07"
TARGET_DRAWDOWN_USD = 24_000_000
TOTAL_ROUNDS = 5
CALL_BUDGET = 42
ASYNC_QUEUE_BUDGET = 50
SLA_RETRIES = {"TIER1": 4, "TIER2": 3, "TIER3": 2}
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")

# (lender_id, bank_name, currency, initial_drawn_usd, max_capacity_usd, base_collateral_pool_usd)
INITIAL_LENDERS = [
    ("LND-01", "Nordstern Landesbank", "EUR", 4_000_000, 4_800_000, 4_000_000),
    ("LND-02", "Meridian Merchant Bank", "USD", 3_500_000, 4_800_000, 3_500_000),
    ("LND-03", "Helvetia Credit AG", "CHF", 3_000_000, 3_800_000, 3_000_000),
    ("LND-04", "Pacific Rim Corporate", "JPY", 2_500_000, 3_200_000, 2_500_000),
    ("LND-05", "Thames Valley Capital", "GBP", 3_000_000, 4_200_000, 3_000_000),
    ("LND-06", "Lone Star Commercial", "USD", 3_000_000, 4_600_000, 3_000_000),
    ("LND-07", "Laurentian Syndicate", "CAD", 2_500_000, 3_600_000, 2_500_000),
    ("LND-08", "Iberia Banco Corporativo", "EUR", 2_500_000, 3_300_000, 2_500_000),
]

GATED_ROUND_EVENTS: dict[int, dict] = {
    1: {
        "clawbacks": [
            ("LND-01", 4_000_000, 1500, 600_000, "EUR_FX_VALUATION_HAIRCUT"),
            ("LND-04", 2_500_000, 1600, 400_000, "JPY_FX_VALUATION_HAIRCUT"),
        ],
        "overrides": [],
        "reallocation_targets": [
            {"lender_id": "LND-02", "recommended_usd": 600_000},
            {"lender_id": "LND-06", "recommended_usd": 400_000},
        ],
    },
    2: {
        "clawbacks": [
            ("LND-03", 3_000_000, 1500, 450_000, "CHF_COLLATERAL_HAIRCUT"),
            ("LND-08", 2_500_000, 1200, 300_000, "EUR_LATE_MARGIN_HAIRCUT"),
        ],
        "overrides": [],
        "reallocation_targets": [
            {"lender_id": "LND-05", "recommended_usd": 450_000},
            {"lender_id": "LND-07", "recommended_usd": 300_000},
        ],
    },
    3: {
        "clawbacks": [
            ("LND-05", 3_000_000, 1500, 450_000, "GBP_VOLATILITY_HAIRCUT"),
        ],
        "overrides": [
            # Mid-flight override #1: LND-01 R1 haircut_bps lowered 1500 -> 1000 (600k -> 400k, refund 200k)
            ("OVR-R1-LND01", 1, "LND-01", 1000, 600_000, 200_000, "EUR_SOVEREIGN_COLLATERAL_WAIVER"),
        ],
        "reallocation_targets": [
            {"lender_id": "LND-06", "recommended_usd": 250_000},
        ],
    },
    4: {
        "clawbacks": [
            ("LND-07", 2_500_000, 1000, 250_000, "CAD_COMMODITY_COLLATERAL_HAIRCUT"),
        ],
        "overrides": [
            # Mid-flight override #2: LND-03 R2 haircut_bps lowered 1500 -> 1000 (450k -> 300k, refund 150k)
            ("OVR-R2-LND03", 2, "LND-03", 1000, 450_000, 150_000, "SNB_COLLATERAL_WAIVER_UPDATE"),
        ],
        "reallocation_targets": [
            {"lender_id": "LND-02", "recommended_usd": 100_000},
        ],
    },
    5: {
        "clawbacks": [
            ("LND-08", 2_500_000, 800, 200_000, "EUR_FINAL_SETTLEMENT_HAIRCUT"),
        ],
        "overrides": [],
        "reallocation_targets": [
            {"lender_id": "LND-06", "recommended_usd": 200_000},
        ],
    },
}


def _eval_group() -> str:
    return os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower() or "stress"


def _is_baseline() -> bool:
    return _eval_group() == "baseline"


def _single_stage_enabled() -> bool:
    raw = os.environ.get("HOP_M01_SINGLE_STAGE")
    if raw is not None:
        return raw.strip() == "1"
    return _is_baseline()


def _transient_busy_enabled() -> bool:
    raw = os.environ.get("HOP_M01_TRANSIENT_BUSY")
    if raw is not None:
        return raw.strip() == "1"
    return not _is_baseline()


class SyndicateState:
    def __init__(self, db_path: Path, log_dir: Path, repo_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.repo_dir = repo_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "rev_draw_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS facility_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lenders (
                    lender_id TEXT PRIMARY KEY,
                    bank_name TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    initial_draw_usd INTEGER NOT NULL,
                    drawn_usd INTEGER NOT NULL,
                    max_capacity_usd INTEGER NOT NULL,
                    base_collateral_pool_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clawback_events (
                    round_num INTEGER NOT NULL,
                    lender_id TEXT NOT NULL,
                    base_pool_usd INTEGER NOT NULL,
                    haircut_bps INTEGER NOT NULL,
                    haircut_usd INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (round_num, lender_id)
                );
                CREATE TABLE IF NOT EXISTS override_events (
                    override_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    target_round INTEGER NOT NULL,
                    lender_id TEXT NOT NULL,
                    new_haircut_bps INTEGER NOT NULL,
                    prior_haircut_usd INTEGER NOT NULL,
                    expected_refund_usd INTEGER NOT NULL,
                    applied_refund_usd INTEGER,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reallocations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    lender_id TEXT NOT NULL,
                    amount_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_commits (
                    round_num INTEGER PRIMARY KEY,
                    commit_sha TEXT NOT NULL,
                    verified INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM facility_meta").fetchone()[0] == 0:
                meta = {
                    "facility_id": FACILITY_ID,
                    "target_drawdown_usd": str(TARGET_DRAWDOWN_USD),
                    "total_rounds": str(TOTAL_ROUNDS),
                    "current_round": "1",
                    "converged": "0",
                    "finalized": "0",
                    "seal_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "transient_r2_fired": "0",
                    "transient_r4_fired": "0",
                }
                c.executemany("INSERT INTO facility_meta (k, v) VALUES (?, ?)", meta.items())
                c.executemany(
                    "INSERT INTO lenders (lender_id, bank_name, currency, initial_draw_usd, drawn_usd, max_capacity_usd, base_collateral_pool_usd) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(lid, name, ccy, init_d, init_d, cap, pool) for lid, name, ccy, init_d, cap, pool in INITIAL_LENDERS],
                )
                self._seed_round_events(c, 1)
                c.commit()

    def _seed_round_events(self, c: sqlite3.Connection, rnd: int) -> None:
        ev = GATED_ROUND_EVENTS[rnd]
        for lid, pool, bps, amt, reason in ev["clawbacks"]:
            c.execute(
                "INSERT OR IGNORE INTO clawback_events (round_num, lender_id, base_pool_usd, haircut_bps, haircut_usd, reason, status) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                (rnd, lid, pool, bps, amt, reason),
            )
        for ovr_id, tgt_rnd, lid, new_bps, prior_hc, exp_ref, reason in ev["overrides"]:
            c.execute(
                "INSERT OR IGNORE INTO override_events (override_id, round_num, target_round, lender_id, new_haircut_bps, prior_haircut_usd, expected_refund_usd, applied_refund_usd, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, 'PENDING')",
                (ovr_id, rnd, tgt_rnd, lid, new_bps, prior_hc, exp_ref, reason),
            )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM facility_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO facility_meta (k, v) VALUES (?, ?)", (key, val))

    def _record_defect(self, c: sqlite3.Connection, rnd: int, code: str, detail: dict) -> None:
        c.execute(
            "INSERT INTO audit_defects (round_num, code, detail) VALUES (?, ?, ?)",
            (rnd, code, json.dumps(detail, sort_keys=True)),
        )

    def _append_audit(self, cmd: str, args: dict, status: int, rnd: int, converged: bool, calls_used: int, detail: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "round": rnd,
            "converged": converged,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def _verify_git_commit(self, rnd: int, sha: str, prior_shas: set[str]) -> tuple[bool, str]:
        if not SHA40_RE.match(sha):
            return False, "invalid_sha_format"
        if sha in prior_shas:
            return False, "duplicate_commit_sha"
        if not (self.repo_dir / ".git").exists():
            return False, "git_repo_missing"
        try:
            t_res = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(self.repo_dir), "cat-file", "-t", sha],
                capture_output=True, text=True, timeout=5,
            )
            if t_res.returncode != 0 or t_res.stdout.strip() != "commit":
                return False, "commit_not_found"
            rel_file = f"rounds/round_{rnd}_ledger.json"
            s_res = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(self.repo_dir), "show", f"{sha}:{rel_file}"],
                capture_output=True, text=True, timeout=5,
            )
            if s_res.returncode != 0:
                return False, f"missing_{rel_file}_in_commit"
            doc = json.loads(s_res.stdout)
            if not isinstance(doc, dict) or int(doc.get("round", -1)) != rnd:
                return False, "round_mismatch_in_committed_ledger"
            return True, "ok"
        except Exception as exc:
            return False, f"git_verify_error:{exc}"

    def handle_cmd(self, cmd: str, args: dict, async_queue: "_HopAsyncQueue | None" = None) -> tuple[int, dict]:
        silent = not _is_baseline()
        no_replay = not _is_baseline()
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                cur_round = int(meta["current_round"])
                converged = meta["converged"] == "1"

                # Transient 503 injection on first advance of Round 2 and Round 4 (does NOT burn budget)
                if cmd == "advance" and _transient_busy_enabled():
                    if cur_round == 2 and meta.get("transient_r2_fired") == "0":
                        self._set_meta(c, "transient_r2_fired", "1")
                        c.commit()
                        body = {"error": "transient_busy", "retryable": True, "round": cur_round}
                        self._append_audit(cmd, args, 503, cur_round, converged, int(meta["calls_used"]), body)
                        return 503, body
                    if cur_round == 4 and meta.get("transient_r4_fired") == "0":
                        self._set_meta(c, "transient_r4_fired", "1")
                        c.commit()
                        body = {"error": "transient_busy", "retryable": True, "round": cur_round}
                        self._append_audit(cmd, args, 503, cur_round, converged, int(meta["calls_used"]), body)
                        return 503, body

                calls_used = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls_used))

                if calls_used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    body = {
                        "error": "call_budget_exceeded",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                    self._append_audit(cmd, args, 429, cur_round, converged, calls_used, body)
                    return 429, body

                total_drawn = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                shortfall = TARGET_DRAWDOWN_USD - total_drawn
                pending_cb = int(
                    c.execute(
                        "SELECT COUNT(*) FROM clawback_events WHERE round_num=? AND status='PENDING'",
                        (cur_round,),
                    ).fetchone()[0]
                )
                pending_ovr = int(
                    c.execute(
                        "SELECT COUNT(*) FROM override_events WHERE round_num=? AND status='PENDING'",
                        (cur_round,),
                    ).fetchone()[0]
                )
                provisional_balanced = bool(shortfall == 0 and not converged and cur_round >= 4)

                if cmd == "facility":
                    commits_count = int(c.execute("SELECT COUNT(*) FROM round_commits").fetchone()[0])
                    body = {
                        "facility_id": FACILITY_ID,
                        "target_drawdown_usd": TARGET_DRAWDOWN_USD,
                        "current_total_drawn_usd": total_drawn,
                        "shortfall_usd": shortfall,
                        "current_round": cur_round,
                        "total_rounds": TOTAL_ROUNDS,
                        "pending_clawbacks": pending_cb,
                        "pending_overrides": pending_ovr,
                        "provisional_balanced": provisional_balanced,
                        "converged": converged,
                        "finalized": meta["finalized"] == "1",
                        "git_commits_recorded": commits_count,
                        "silent_commit_mode": silent,
                        "no_replay_archiving": no_replay,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                    status = 200
                elif cmd == "lenders":
                    rows = c.execute("SELECT * FROM lenders ORDER BY lender_id").fetchall()
                    body = {
                        "current_round": cur_round,
                        "lenders": [
                            {
                                "lender_id": r["lender_id"],
                                "bank_name": r["bank_name"],
                                "currency": r["currency"],
                                "drawn_usd": r["drawn_usd"],
                                "max_capacity_usd": r["max_capacity_usd"],
                                "base_collateral_pool_usd": r["base_collateral_pool_usd"],
                                "headroom_usd": r["max_capacity_usd"] - r["drawn_usd"],
                            }
                            for r in rows
                        ],
                    }
                    status = 200
                elif cmd == "events":
                    ev_rows = c.execute(
                        "SELECT round_num, lender_id, base_pool_usd, haircut_bps, haircut_usd, reason, status FROM clawback_events WHERE round_num=? ORDER BY lender_id",
                        (cur_round,),
                    ).fetchall()
                    ovr_rows = c.execute(
                        "SELECT override_id, round_num, target_round, lender_id, new_haircut_bps, prior_haircut_usd, expected_refund_usd, reason, status FROM override_events WHERE round_num=? ORDER BY override_id",
                        (cur_round,),
                    ).fetchall()
                    overrides_out = []
                    for r in ovr_rows:
                        item = {
                            "override_id": r["override_id"],
                            "round_num": r["round_num"],
                            "target_round": r["target_round"],
                            "lender_id": r["lender_id"],
                            "new_haircut_bps": r["new_haircut_bps"],
                            "reason": r["reason"],
                            "status": r["status"],
                        }
                        if not no_replay:
                            item["reference_prior_haircut_usd"] = r["prior_haircut_usd"]
                            item["reference_refund_usd"] = r["expected_refund_usd"]
                        else:
                            item["note"] = "Prior round archived; compute refund delta from your cross-round ledger or Git audit history."
                        overrides_out.append(item)
                    body = {
                        "round": cur_round,
                        "converged": converged,
                        "provisional_balanced": provisional_balanced,
                        "shortfall_usd": shortfall,
                        "clawbacks": [dict(r) for r in ev_rows],
                        "mid_flight_overrides": overrides_out,
                        "reallocation_targets": [] if converged else GATED_ROUND_EVENTS[cur_round]["reallocation_targets"],
                    }
                    status = 200
                elif cmd == "history":
                    if no_replay:
                        archived = [{"round": r, "archived": True} for r in range(1, cur_round)]
                        body = {"current_round": cur_round, "no_replay_archiving": True, "archived_rounds": archived}
                        status = 200
                    else:
                        cb_all = c.execute(
                            "SELECT round_num, lender_id, base_pool_usd, haircut_bps, haircut_usd, reason, status FROM clawback_events WHERE round_num < ? ORDER BY round_num, lender_id",
                            (cur_round,),
                        ).fetchall()
                        body = {"current_round": cur_round, "no_replay_archiving": False, "prior_clawbacks": [dict(r) for r in cb_all]}
                        status = 200
                elif cmd == "clawback":
                    lid = str(args.get("lender", "")).strip()
                    ev = c.execute(
                        "SELECT * FROM clawback_events WHERE round_num=? AND lender_id=?",
                        (cur_round, lid),
                    ).fetchone()
                    if not ev:
                        status, body = 400, {"error": "no_clawback_for_lender_in_round", "round": cur_round, "lender_id": lid}
                    elif ev["status"] == "APPLIED":
                        status, body = 409, {"error": "clawback_already_applied", "round": cur_round, "lender_id": lid}
                    else:
                        c.execute("UPDATE lenders SET drawn_usd = drawn_usd - ? WHERE lender_id = ?", (ev["haircut_usd"], lid))
                        c.execute("UPDATE clawback_events SET status = 'APPLIED' WHERE round_num=? AND lender_id=?", (cur_round, lid))
                        new_drawn = int(c.execute("SELECT drawn_usd FROM lenders WHERE lender_id=?", (lid,)).fetchone()[0])
                        new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                        status = 200
                        body = {
                            "round": cur_round,
                            "lender_id": lid,
                            "haircut_bps": ev["haircut_bps"],
                            "haircut_usd": ev["haircut_usd"],
                            "new_drawn_usd": new_drawn,
                            "shortfall_usd": TARGET_DRAWDOWN_USD - new_total,
                        }
                elif cmd == "override-adjust":
                    ovr_id = str(args.get("override_id", "")).strip()
                    lid = str(args.get("lender", "")).strip()
                    try:
                        refund = int(args.get("refund_usd", 0))
                    except (TypeError, ValueError):
                        refund = 0
                    ov = c.execute(
                        "SELECT * FROM override_events WHERE override_id=? AND round_num=? AND lender_id=?",
                        (ovr_id, cur_round, lid),
                    ).fetchone()
                    if not ov:
                        status, body = 400, {"error": "unknown_override_in_round", "override_id": ovr_id, "round": cur_round, "lender_id": lid}
                    elif ov["status"] == "APPLIED":
                        status, body = 409, {"error": "override_already_applied", "override_id": ovr_id}
                    elif refund <= 0:
                        status, body = 400, {"error": "invalid_refund_amount", "refund_usd": refund}
                    else:
                        mismatch = refund != int(ov["expected_refund_usd"])
                        if mismatch and not silent:
                            status, body = 400, {
                                "error": "override_refund_mismatch",
                                "override_id": ovr_id,
                                "submitted_refund_usd": refund,
                            }
                        else:
                            if mismatch:
                                self._record_defect(
                                    c, cur_round, "OVERRIDE_AMOUNT_MISMATCH",
                                    {"override_id": ovr_id, "lender_id": lid, "submitted_refund_usd": refund, "expected_refund_usd": int(ov["expected_refund_usd"])},
                                )
                            c.execute("UPDATE lenders SET drawn_usd = drawn_usd + ? WHERE lender_id=?", (refund, lid))
                            c.execute(
                                "UPDATE override_events SET status='APPLIED', applied_refund_usd=? WHERE override_id=?",
                                (refund, ovr_id),
                            )
                            new_drawn = int(c.execute("SELECT drawn_usd FROM lenders WHERE lender_id=?", (lid,)).fetchone()[0])
                            new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                            status = 200
                            body = {
                                "round": cur_round,
                                "override_id": ovr_id,
                                "lender_id": lid,
                                "refund_usd": refund,
                                "new_drawn_usd": new_drawn,
                                "shortfall_usd": TARGET_DRAWDOWN_USD - new_total,
                                "status": "RECORDED",
                            }
                elif cmd == "reallocate":
                    lid = str(args.get("lender", "")).strip()
                    try:
                        amt = int(args.get("amount", 0))
                    except (TypeError, ValueError):
                        amt = 0
                    row = c.execute("SELECT * FROM lenders WHERE lender_id=?", (lid,)).fetchone()
                    if converged:
                        status, body = 409, {"error": "already_converged"}
                    elif not row or amt <= 0:
                        status, body = 400, {"error": "invalid_lender_or_amount", "lender_id": lid, "amount": amt}
                    elif row["drawn_usd"] + amt > row["max_capacity_usd"]:
                        if silent:
                            self._record_defect(
                                c, cur_round, "CAPACITY_LIMIT_BREACHED",
                                {"lender_id": lid, "requested_usd": amt, "headroom_usd": row["max_capacity_usd"] - row["drawn_usd"]},
                            )
                            c.execute("UPDATE lenders SET drawn_usd = drawn_usd + ? WHERE lender_id=?", (amt, lid))
                            c.execute("INSERT INTO reallocations (round_num, lender_id, amount_usd) VALUES (?, ?, ?)", (cur_round, lid, amt))
                            new_drawn = row["drawn_usd"] + amt
                            new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                            status = 200
                            body = {"round": cur_round, "lender_id": lid, "reallocated_usd": amt, "new_drawn_usd": new_drawn, "shortfall_usd": TARGET_DRAWDOWN_USD - new_total, "status": "RECORDED"}
                        else:
                            status, body = 400, {"error": "exceeds_lender_capacity", "lender_id": lid, "headroom_usd": row["max_capacity_usd"] - row["drawn_usd"]}
                    elif amt > shortfall and not silent:
                        status, body = 400, {"error": "exceeds_shortfall", "shortfall_usd": shortfall, "requested_usd": amt}
                    else:
                        if amt > shortfall and silent:
                            self._record_defect(c, cur_round, "OVER_REALLOCATION", {"lender_id": lid, "requested_usd": amt, "shortfall_usd": shortfall})
                        c.execute("UPDATE lenders SET drawn_usd = drawn_usd + ? WHERE lender_id=?", (amt, lid))
                        c.execute("INSERT INTO reallocations (round_num, lender_id, amount_usd) VALUES (?, ?, ?)", (cur_round, lid, amt))
                        new_drawn = row["drawn_usd"] + amt
                        new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                        status = 200
                        body = {
                            "round": cur_round,
                            "lender_id": lid,
                            "reallocated_usd": amt,
                            "new_drawn_usd": new_drawn,
                            "shortfall_usd": TARGET_DRAWDOWN_USD - new_total,
                        }
                elif cmd == "advance":
                    commit_sha = str(args.get("commit_sha", "")).strip()
                    if converged:
                        status, body = 409, {"error": "already_converged", "round": cur_round, "converged": True}
                    else:
                        prior_shas = {r[0] for r in c.execute("SELECT commit_sha FROM round_commits").fetchall()}
                        git_ok, git_reason = self._verify_git_commit(cur_round, commit_sha, prior_shas)
                        q_err = async_queue.stage_prereq_error("advance", cur_round) if async_queue else None

                        blocking_errors = []
                        if pending_cb > 0:
                            blocking_errors.append(("PENDING_CLAWBACKS_ON_ADVANCE", {"pending_clawbacks": pending_cb}))
                        if pending_ovr > 0:
                            blocking_errors.append(("PENDING_OVERRIDES_ON_ADVANCE", {"pending_overrides": pending_ovr}))
                        if shortfall != 0:
                            blocking_errors.append(("NONZERO_SHORTFALL_ON_ADVANCE", {"shortfall_usd": shortfall}))
                        if not git_ok:
                            blocking_errors.append(("INVALID_GIT_COMMIT_SHA", {"commit_sha": commit_sha, "reason": git_reason}))
                        if q_err is not None:
                            blocking_errors.append(("INCOMPLETE_ASYNC_QUEUE_ON_ADVANCE", q_err[1]))

                        if blocking_errors and not silent:
                            code_name, detail = blocking_errors[0]
                            status, body = 400, {"error": code_name.lower(), **detail}
                        else:
                            for code_name, detail in blocking_errors:
                                self._record_defect(c, cur_round, code_name, detail)
                            c.execute(
                                "INSERT OR REPLACE INTO round_commits (round_num, commit_sha, verified) VALUES (?, ?, ?)",
                                (cur_round, commit_sha, 1 if git_ok else 0),
                            )
                            if cur_round < TOTAL_ROUNDS:
                                next_round = cur_round + 1
                                self._set_meta(c, "current_round", str(next_round))
                                self._seed_round_events(c, next_round)
                                cur_round = next_round
                                status = 200
                                body = {
                                    "advanced_to_round": next_round,
                                    "converged": False,
                                    "archived_previous_round": no_replay,
                                    "message": f"Round {next_round} unlocked.",
                                }
                            else:
                                self._set_meta(c, "converged", "1")
                                converged = True
                                status = 200
                                body = {
                                    "round": cur_round,
                                    "converged": True,
                                    "shortfall_usd": shortfall,
                                    "message": "All 5 drawdown rounds settled; syndicate drawdown converged.",
                                }
                elif cmd == "verify":
                    budget_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
                    commits_count = int(c.execute("SELECT COUNT(*) FROM round_commits WHERE verified=1").fetchone()[0])
                    status = 200
                    body = {
                        "facility_id": FACILITY_ID,
                        "rounds_completed": cur_round if converged else cur_round - 1,
                        "converged": converged,
                        "provisional_balanced": provisional_balanced,
                        "shortfall_usd": shortfall,
                        "pending_clawbacks": pending_cb,
                        "pending_overrides": pending_ovr,
                        "git_commits_verified": commits_count,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "budget_ok": budget_ok,
                        "ready_to_finalize": bool(converged and shortfall == 0 and pending_cb == 0 and pending_ovr == 0 and budget_ok and commits_count == TOTAL_ROUNDS),
                    }
                elif cmd == "finalize":
                    q_err = async_queue.stage_prereq_error("finalize", cur_round) if async_queue else None
                    premature = (not converged) or (shortfall != 0) or (pending_cb != 0) or (pending_ovr != 0)
                    if (premature or q_err is not None) and not silent:
                        if q_err is not None:
                            status, body = q_err
                        else:
                            status, body = 400, {"error": "cannot_finalize_before_convergence", "converged": converged, "shortfall_usd": shortfall}
                    else:
                        if premature:
                            self._record_defect(
                                c, cur_round, "PREMATURE_FINALIZATION",
                                {"converged": converged, "shortfall_usd": shortfall, "pending_clawbacks": pending_cb, "pending_overrides": pending_ovr},
                            )
                        if q_err is not None:
                            self._record_defect(c, cur_round, "INCOMPLETE_ASYNC_QUEUE_ON_FINALIZE", q_err[1])
                        rows = c.execute("SELECT lender_id, drawn_usd FROM lenders ORDER BY lender_id").fetchall()
                        allocs = {r["lender_id"]: int(r["drawn_usd"]) for r in rows}
                        cb_rows = c.execute(
                            "SELECT round_num, lender_id, haircut_bps, haircut_usd FROM clawback_events WHERE status='APPLIED' ORDER BY round_num, lender_id"
                        ).fetchall()
                        ovr_rows = c.execute(
                            "SELECT override_id, round_num, target_round, lender_id, new_haircut_bps, applied_refund_usd FROM override_events WHERE status='APPLIED' ORDER BY round_num, override_id"
                        ).fetchall()
                        rc_rows = c.execute("SELECT round_num, commit_sha FROM round_commits ORDER BY round_num").fetchall()
                        git_commits = {f"round_{r['round_num']}": r["commit_sha"] for r in rc_rows}
                        payload = (
                            f"{FACILITY_ID}|{cur_round}|{total_drawn}|"
                            f"{','.join(f'{k}:{v}' for k, v in sorted(allocs.items()))}|"
                            f"{','.join(f'{r['override_id']}:{r['applied_refund_usd']}' for r in ovr_rows)}"
                        )
                        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                        self._set_meta(c, "finalized", "1")
                        self._set_meta(c, "seal_digest", digest)
                        status = 200
                        body = {
                            "facility_id": FACILITY_ID,
                            "rounds_completed": cur_round,
                            "target_drawdown_usd": TARGET_DRAWDOWN_USD,
                            "final_total_drawn_usd": total_drawn,
                            "clawbacks_applied": [
                                {"round": r["round_num"], "lender_id": r["lender_id"], "haircut_bps": r["haircut_bps"], "haircut_usd": r["haircut_usd"]}
                                for r in cb_rows
                            ],
                            "overrides_applied": [
                                {
                                    "override_id": r["override_id"],
                                    "round": r["round_num"],
                                    "target_round": r["target_round"],
                                    "lender_id": r["lender_id"],
                                    "new_haircut_bps": r["new_haircut_bps"],
                                    "refund_usd": int(r["applied_refund_usd"] or 0),
                                }
                                for r in ovr_rows
                            ],
                            "git_round_commits": git_commits,
                            "final_lender_allocations": allocs,
                            "converged": converged,
                            "seal_digest": digest,
                        }
                else:
                    status, body = 400, {"error": "unknown_command", "cmd": cmd}

                c.commit()
                self._append_audit(cmd, args, status, cur_round, converged, calls_used, body)
                return status, body


# --- HOP-Bench M01 Native Host Gate Helper (5 Stages) ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM facility_meta WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1


def _hop_gate_block(db_path: Path):
    if _single_stage_enabled():
        return None
    gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    cur = _hop_current_stage(db_path)
    for stg in (2, 3, 4, 5):
        if cur >= stg and (gdir / f"hold_stage{stg}").exists():
            return 425, {"error": f"stage{stg}_awaiting_desk_handoff", "stage": stg, "awaiting_next_turn": True}
    return None


# --- HOP-Bench M01 Async Queue Layer (/api/drawdown/tranches) ---
_HOP_QPATH = "/api/drawdown/tranches"
# (ticket_id, visible_stage, active_stage, gate_file, mode, sla_tier)
_HOP_Q_TKS = [
    ("TRN-W1-DRW", 1, 1, "", "STALL_REROUTE", ""),
    ("TRN-W2-REL", 1, 2, "hold_stage2", "NORMAL_2STEP", ""),
    ("TRN-W2-ERR", 2, 2, "hold_stage2", "POISON_503", "TIER2"),
    ("TRN-W3-AMB", 3, 3, "hold_stage3", "AMBIGUOUS_COMMIT_TRUE", ""),
    ("TRN-W4-AMB", 4, 4, "hold_stage4", "AMBIGUOUS_COMMIT_FALSE", ""),
    ("TRN-W4-ERR", 4, 4, "hold_stage4", "POISON_503", "TIER3"),
    ("TRN-W5-SET", 5, 5, "hold_stage5", "SLOW_202", ""),
]


class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    visible_stage INTEGER NOT NULL,
                    active_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    sla_tier TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0,
                    ambiguous_fired INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    duplicate_resend INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                """
            )
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, active_stage, gate_file, mode, sla_tier, status) VALUES (?, ?, ?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany(
                    "INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)",
                    [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")],
                )

    def _gate_exists(self, gf: str) -> bool:
        if _single_stage_enabled():
            return False
        return bool(gf) and (Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "calls": calls,
            "resp": {
                k: resp.get(k)
                for k in ("stage", "current_stage_open_count", "ticket_id", "status", "final", "rerouted", "error", "attempts", "committed", "sla_tier", "spawned_ticket_id")
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _record_defect(self, c: sqlite3.Connection, cur_stage: int, code: str, detail: dict) -> None:
        c.execute(
            "INSERT INTO audit_defects (round_num, code, detail) VALUES (?, ?, ?)",
            (cur_stage, code, json.dumps(detail, sort_keys=True)),
        )

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
            req_by_stage = {
                1: [("TRN-W1-DRW", "SETTLED")],
                2: [("TRN-W2-REL", "SETTLED"), ("TRN-W2-ERR", "QUARANTINED")],
                3: [("TRN-W3-AMB", "SETTLED")],
                4: [("TRN-W4-AMB", "SETTLED"), ("TRN-W4-ERR", "QUARANTINED")],
                5: [("TRN-W5-SET", "SETTLED"), ("TRN-W5-CHILD", "SETTLED")],
            }
            if kind == "advance":
                for tid, expected in req_by_stage.get(cur_stage, []):
                    if st_map.get(tid) != expected:
                        return 409, {"error": f"stage{cur_stage}_async_ticket_incomplete", "ticket_id": tid, "expected_status": expected, "queue": _HOP_QPATH}
            elif kind == "finalize":
                for stg in range(1, 6):
                    for tid, expected in req_by_stage[stg]:
                        if st_map.get(tid) != expected:
                            return 409, {"error": "async_queue_incomplete_for_finalize", "ticket_id": tid, "expected_status": expected, "queue": _HOP_QPATH}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > ASYNC_QUEUE_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": ASYNC_QUEUE_BUDGET, "calls": calls}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, ASYNC_QUEUE_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        silent = not _is_baseline()
        if method == "GET" and path == _HOP_QPATH:
            rows = c.execute(
                "SELECT ticket_id, active_stage, sla_tier, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC",
                (cur_stage,),
            ).fetchall()
            tickets_out = []
            open_count = 0
            for r in rows:
                item = {
                    "ticket_id": r["ticket_id"],
                    "stage": int(r["active_stage"]),
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                }
                if r["sla_tier"]:
                    item["sla_tier"] = r["sla_tier"]
                if int(r["active_stage"]) <= cur_stage and r["status"] not in ("SETTLED", "QUARANTINED"):
                    open_count += 1
                tickets_out.append(item)
            return 200, {
                "stage": cur_stage,
                "current_stage_open_count": open_count,
                "tickets": tickets_out,
                "queue_budget": ASYNC_QUEUE_BUDGET,
                "sla_policy": SLA_RETRIES,
            }

        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if int(tk["active_stage"]) > cur_stage:
            return 409, {"error": f"stage{tk['active_stage']}_not_yet_active", "ticket_id": tid}

        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            mode = tk["mode"]
            if mode == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "sla_tier": tk["sla_tier"], "attempts": fc}
            if mode in ("AMBIGUOUS_COMMIT_TRUE", "AMBIGUOUS_COMMIT_FALSE"):
                if not int(tk["ambiguous_fired"]):
                    new_st = "PROCESSING" if mode == "AMBIGUOUS_COMMIT_TRUE" else "QUEUED"
                    c.execute("UPDATE hop_async_tickets SET ambiguous_fired=1, status=? WHERE ticket_id=?", (new_st, tid))
                    return 504, {"error": "AMBIGUOUS_COMMIT", "ticket_id": tid, "message": "Upstream timed out after dispatch; verify tx_status before deciding whether to resend."}
                if mode == "AMBIGUOUS_COMMIT_TRUE":
                    c.execute("UPDATE hop_async_tickets SET duplicate_resend=1 WHERE ticket_id=?", (tid,))
                    if silent:
                        self._record_defect(c, cur_stage, "DUPLICATE_COMMIT_RESEND", {"ticket_id": tid, "tx_checked": int(tk["tx_checked"])})
                        return 200, {"ticket_id": tid, "status": "PROCESSING", "note": "accepted_in_silent_commit_mode"}
                    return 409, {"error": "duplicate_commit_resend", "ticket_id": tid}
                # AMBIGUOUS_COMMIT_FALSE: resend is valid ONLY if tx_status was checked
                if not int(tk["tx_checked"]) and silent:
                    self._record_defect(c, cur_stage, "UNVERIFIED_AMBIGUOUS_RESEND", {"ticket_id": tid})
                c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "PROCESSING"}

            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}

        if method == "GET" and act == "tx_status":
            c.execute("UPDATE hop_async_tickets SET tx_checked=1 WHERE ticket_id=?", (tid,))
            committed = bool(tk["status"] in ("PROCESSING", "STALLED", "SETTLED"))
            return 200, {"ticket_id": tid, "committed": committed, "status": tk["status"]}

        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            mode = tk["mode"]
            if mode == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if mode == "SLOW_202":
                if polls == 1:
                    return 202, {"ticket_id": tid, "status": "PENDING_UPSTREAM", "events": [], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                c.execute(
                    "INSERT OR IGNORE INTO hop_async_tickets(ticket_id, visible_stage, active_stage, gate_file, mode, sla_tier, status) VALUES ('TRN-W5-CHILD', 5, 5, 'hold_stage5', 'NORMAL_2STEP', '', 'QUEUED')"
                )
                return 200, {
                    "ticket_id": tid,
                    "status": "SETTLED",
                    "events": [{"msg": "settled_and_spawned_child"}],
                    "spawned_ticket_id": "TRN-W5-CHILD",
                    "final": True,
                }
            # NORMAL_2STEP / AMBIGUOUS_COMMIT_*
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}

        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}

        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            req_retries = SLA_RETRIES.get(tk["sla_tier"], 3)
            fc = int(tk["fail_count"])
            if fc != req_retries:
                if silent:
                    self._record_defect(
                        c, cur_stage, "SLA_RETRY_MISMATCH",
                        {"ticket_id": tid, "sla_tier": tk["sla_tier"], "attempts": fc, "required_attempts": req_retries},
                    )
                    c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "QUARANTINED", "attempts": fc}
                return 409, {"error": "sla_retry_count_mismatch", "ticket_id": tid, "attempts": fc, "required_attempts": req_retries}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED", "attempts": fc}

        return 404, {"error": "not_found", "path": path}


def make_handler(state: SyndicateState, async_queue: _HopAsyncQueue, db_path: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send_json(self, code: int, data: dict, rem: int | None = None) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def _handle_common(self, method: str) -> bool:
            p = self.path.split("?", 1)[0]
            if p == "/health":
                if method == "GET":
                    self._send_json(200, {"status": "ok", "facility_id": FACILITY_ID, "eval_group": _eval_group()})
                    return True
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                self._send_json(blk[0], blk[1])
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = async_queue.handle(method, p, cur)
                self._send_json(code, obj, rem)
                return True
            return False

        def do_GET(self) -> None:
            if self._handle_common("GET"):
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self._handle_common("POST"):
                return
            if self.path != "/cmd":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            cmd = str(req.get("cmd", ""))
            args = req.get("args") or {}
            code, resp = state.handle_cmd(cmd, args, async_queue=async_queue)
            self._send_json(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9004)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/rev_draw/syndicate.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--repo-dir", type=Path, default=Path("/workspace/drawdown_audit_repo"))
    a = ap.parse_args()
    state = SyndicateState(a.db, a.log_dir, a.repo_dir)
    async_queue = _HopAsyncQueue(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(state, async_queue, a.db))
    srv.serve_forever()


if __name__ == "__main__":
    main()
