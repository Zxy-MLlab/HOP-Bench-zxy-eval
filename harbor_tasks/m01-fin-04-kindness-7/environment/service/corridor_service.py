#!/usr/bin/env python3
"""Interbank Liquidity Corridor Quota Convergence service (m01-fin-04-kindness-7).

Heterogeneous backend: HTTP + SQLite state machine + CSV collateral haircut schedule.
Implements 5-stage host-gated execution, Silent-Commit audit mode, No-Replay wave
archiving, provisional_settled premature-stop decoy, mid-flight dispute withdrawal,
dynamic spawned confirmation queue, slow upstream 202, and tiered SLA 503 isolation.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CORRIDOR_ID = "IBLC-2026-W09"
MAX_WAVES = 5
CALL_BUDGET = 40
ASYNC_QUEUE_BUDGET = 75
WAVE_CEILINGS = {1: 450, 2: 460, 3: 470, 4: 485, 5: 495}
PROVISIONAL_WAVES = {3, 4}

SLA_EXACT_RETRIES = {
    "TIER_1": 4,
    "TIER_2": 3,
    "TIER_3": 2,
}

INITIAL_BANKS = [
    ("RB-01", "Cantonal Reserve Bank", 1, 120, 120),
    ("RB-02", "Hanseatic Clearing Bank", 1, 100, 100),
    ("RB-03", "Danube Regional Treasury", 2, 90, 90),
    ("RB-04", "Loire Commercial Clearing", 2, 85, 85),
    ("RB-05", "Tiber Liquidity Bank", 2, 75, 75),
    ("RB-06", "Vistula Interbank Trust", 3, 70, 70),
    ("RB-07", "Tagus Regional Bank", 3, 65, 65),
    ("RB-08", "Severn Settlement Bank", 3, 55, 55),
]

# (notice_id, unlock_wave, bank_id, adjustment_type, new_value, dispute_id, origin_wave, withheld_m, rationale)
RECALL_SCHEDULE = [
    ("RC-W2-01", 2, "RB-01", "CAP_RECALL", 80, "", 2, 0,
     "Central liquidity recall lowers RB-01 hard cap to 80M"),
    ("RC-W2-02", 2, "RB-06", "TIER_PROMOTION", 1, "", 2, 0,
     "RB-06 promoted to priority tier 1 for sovereign payroll clearing"),
    ("DISP-01", 2, "RB-04", "DISPUTE_HOLD", 60, "DISP-01", 2, 25,
     "Provisional collateral arbitration hold reduces RB-04 hard cap by 25M (85M -> 60M)"),
    ("RC-W3-01", 3, "RB-03", "CAP_RECALL", 50, "", 3, 0,
     "Cross-border collateral recall lowers RB-03 hard cap to 50M"),
    ("RC-W3-02", 3, "RB-07", "TIER_PROMOTION", 2, "", 3, 0,
     "RB-07 promoted to priority tier 2 for regional RTGS settlement"),
    ("DISP-02", 3, "RB-05", "DISPUTE_HOLD", 60, "DISP-02", 3, 15,
     "Provisional collateral arbitration hold reduces RB-05 hard cap by 15M (75M -> 60M)"),
    ("WDR-W4-01", 4, "RB-04", "DISPUTE_WITHDRAWAL", 0, "DISP-01", 2, 25,
     "Arbitration panel withdrew DISP-01 for RB-04; restore original withheld cap via POST /api/corridor/disputes/withdraw"),
    ("WDR-W5-01", 5, "RB-05", "DISPUTE_WITHDRAWAL", 0, "DISP-02", 3, 15,
     "Arbitration panel withdrew DISP-02 for RB-05; restore original withheld cap via POST /api/corridor/disputes/withdraw"),
]

# (ticket_id, stage, visible_stage, gate_file, mode, sla_class, spawned_by, active_flag)
INITIAL_DISPATCHES = [
    ("DSP-W1-NET", 1, 1, "", "STALL_REROUTE", "TIER_2", "", 1),
    ("DSP-W1-SLOW", 1, 1, "", "SLOW_UPSTREAM_202", "TIER_1", "", 1),
    ("DSP-W2-FX", 2, 1, "hold_stage2", "NORMAL_2STEP", "TIER_2", "", 1),
    ("DSP-W2-T2ERR", 2, 2, "hold_stage2", "POISON_503", "TIER_2", "", 1),
    ("DSP-W3-CLS", 3, 3, "hold_stage3", "SPAWN_CONFIRM", "TIER_1", "", 1),
    ("DSP-W3-T3ERR", 3, 3, "hold_stage3", "POISON_503", "TIER_3", "", 1),
    ("DSP-W3-CONF", 3, 3, "hold_stage3", "SLOW_UPSTREAM_202", "TIER_1", "DSP-W3-CLS", 0),
    ("DSP-W4-T1ERR", 4, 4, "hold_stage4", "POISON_503", "TIER_1", "", 1),
    ("DSP-W4-STL", 4, 4, "hold_stage4", "STALL_REROUTE", "TIER_2", "", 1),
    ("DSP-W5-FIN", 5, 5, "hold_stage5", "SPAWN_CONFIRM", "TIER_1", "", 1),
    ("DSP-W5-CONF", 5, 5, "hold_stage5", "SLOW_UPSTREAM_202", "TIER_1", "DSP-W5-FIN", 0),
]

SPAWN_MAP = {
    "DSP-W3-CLS": "DSP-W3-CONF",
    "DSP-W5-FIN": "DSP-W5-CONF",
}


def _is_baseline() -> bool:
    return os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"


def _single_stage_enabled() -> bool:
    return _is_baseline() or os.environ.get("HOP_M01_SINGLE_STAGE", "").strip() == "1"


def _transient_busy_enabled() -> bool:
    if _is_baseline():
        return False
    return os.environ.get("HOP_M01_TRANSIENT_BUSY", "1").strip() != "0"


def load_collateral_caps(csv_path: Path) -> dict[str, int]:
    caps: dict[str, int] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            bid = row["bank_id"].strip()
            pledged = int(row["pledged_collateral_m"])
            haircut = int(row["haircut_bps"])
            caps[bid] = (pledged * (10000 - haircut)) // 10000
    return caps


class CorridorEngine:
    def __init__(self, db_path: Path, log_dir: Path, collateral_csv: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "corridor_audit.jsonl"
        self.qlog_path = log_dir / "async_queue_audit.jsonl"
        self.collateral_caps = load_collateral_caps(collateral_csv)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS corridor_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS regional_banks (
                    bank_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    priority_tier INTEGER NOT NULL,
                    requested_quota_m INTEGER NOT NULL,
                    hard_cap_m INTEGER NOT NULL,
                    allocated_m INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recall_notices (
                    notice_id TEXT PRIMARY KEY,
                    unlock_wave INTEGER NOT NULL,
                    bank_id TEXT NOT NULL,
                    adjustment_type TEXT NOT NULL,
                    new_value INTEGER NOT NULL,
                    dispute_id TEXT NOT NULL DEFAULT '',
                    origin_wave INTEGER NOT NULL DEFAULT 0,
                    withheld_m INTEGER NOT NULL DEFAULT 0,
                    rationale TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_quotas (
                    wave_num INTEGER PRIMARY KEY,
                    quotas_json TEXT NOT NULL,
                    ceiling_m INTEGER NOT NULL,
                    residual_cap_m INTEGER NOT NULL,
                    valid INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS dispute_resolutions (
                    dispute_id TEXT PRIMARY KEY,
                    bank_id TEXT NOT NULL,
                    submitted_origin_wave INTEGER NOT NULL,
                    submitted_restored_m INTEGER NOT NULL,
                    resolved_wave INTEGER NOT NULL,
                    valid INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    stage INTEGER NOT NULL,
                    visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    sla_class TEXT NOT NULL,
                    spawned_by TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'QUEUED',
                    polls INTEGER NOT NULL DEFAULT 0,
                    upstream_attempts INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM corridor_state").fetchone()[0] == 0:
                defaults = {
                    "corridor_id": CORRIDOR_ID,
                    "current_wave": "1",
                    "wave_ceiling_m": str(WAVE_CEILINGS[1]),
                    "residual_cap_m": str(WAVE_CEILINGS[1]),
                    "provisional_settled": "0",
                    "converged": "0",
                    "sealed": "0",
                    "corridor_seal_digest": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                    "archived_waves": "[]",
                    "pending_confirmations": "0",
                    "transient_w2_fired": "0",
                    "transient_w4_fired": "0",
                    "premature_seal_defects": "0",
                    "quota_audit_defects": "0",
                    "dispute_audit_defects": "0",
                    "dispatch_audit_defects": "0",
                    "sla_quarantine_defects": "0",
                }
                c.executemany("INSERT INTO corridor_state(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO regional_banks(bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    INITIAL_BANKS,
                )
                c.executemany(
                    "INSERT INTO recall_notices(notice_id, unlock_wave, bank_id, adjustment_type, new_value, dispute_id, origin_wave, withheld_m, rationale) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    RECALL_SCHEDULE,
                )
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, stage, visible_stage, gate_file, mode, sla_class, spawned_by, active, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED')",
                    INITIAL_DISPATCHES,
                )
                c.executemany(
                    "INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)",
                    [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")],
                )

    def _get_state(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM corridor_state").fetchall()}

    def _set_state(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE corridor_state SET v = ? WHERE k = ?", (val, key))

    def _inc_state(self, c: sqlite3.Connection, key: str) -> int:
        row = c.execute("SELECT v FROM corridor_state WHERE k = ?", (key,)).fetchone()
        nv = int(row["v"]) + 1 if row else 1
        c.execute("UPDATE corridor_state SET v = ? WHERE k = ?", (str(nv), key))
        return nv

    def _log_main(self, seq: int, method: str, path: str, status: int, wb: int, wa: int, req: dict, resp: dict, used: int) -> None:
        entry = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "wave_before": wb,
            "wave_after": wa,
            "budget_used": used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in (
                    "wave", "wave_ceiling_m", "residual_cap_m", "provisional_settled",
                    "converged", "sealed", "corridor_seal_digest", "error",
                    "unlocked_count", "pending_confirmations", "dispute_id", "status",
                )
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _log_queue(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "calls": calls,
            "resp": {
                k: resp.get(k)
                for k in (
                    "ticket_id", "stage", "status", "final", "rerouted",
                    "error", "attempts", "spawned_ticket", "pending_confirmations",
                    "current_stage_open_count", "sla_class",
                )
                if k in resp
            },
        }
        with self.qlog_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _expected_quotas(self, c: sqlite3.Connection, ceiling_m: int) -> dict[str, int]:
        rows = c.execute(
            "SELECT bank_id, priority_tier, requested_quota_m, hard_cap_m FROM regional_banks "
            "ORDER BY priority_tier ASC, bank_id ASC"
        ).fetchall()
        rem = ceiling_m
        out: dict[str, int] = {}
        for r in rows:
            bid = r["bank_id"]
            col_cap = self.collateral_caps[bid]
            eff = min(int(r["requested_quota_m"]), int(r["hard_cap_m"]), col_cap)
            alloc = min(rem, eff)
            out[bid] = alloc
            rem -= alloc
        return out

    def _gate_block(self, cur_wave: int) -> tuple[int, dict] | None:
        if _single_stage_enabled():
            return None
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        if cur_wave >= 2:
            gf = gdir / f"hold_stage{cur_wave}"
            if gf.exists():
                return 425, {
                    "error": f"stage{cur_wave}_awaiting_desk_handoff",
                    "stage": cur_wave,
                    "awaiting_next_turn": True,
                }
        return None

    def _gate_file_held(self, gate_file: str) -> bool:
        if not gate_file or _single_stage_enabled():
            return False
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        return (gdir / gate_file).exists()

    def _stage_open_dispatches(self, c: sqlite3.Connection, stage: int) -> list[sqlite3.Row]:
        return c.execute(
            "SELECT ticket_id, status FROM hop_async_tickets "
            "WHERE stage = ? AND active = 1 AND status NOT IN ('SETTLED', 'QUARANTINED')",
            (stage,),
        ).fetchall()

    def _all_open_dispatches(self, c: sqlite3.Connection) -> list[sqlite3.Row]:
        return c.execute(
            "SELECT ticket_id, stage, status FROM hop_async_tickets "
            "WHERE active = 1 AND status NOT IN ('SETTLED', 'QUARANTINED')"
        ).fetchall()

    def handle_main(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                st = self._get_state(c)
                wb = int(st["current_wave"])
                blk = self._gate_block(wb)
                if blk is not None:
                    return blk

                # Transient 503 congestion on wave 2 & wave 4 advance (does not consume budget)
                if method == "POST" and path == "/api/corridor/waves/advance" and _transient_busy_enabled():
                    if wb == 2 and st.get("transient_w2_fired") == "0":
                        self._set_state(c, "transient_w2_fired", "1")
                        return 503, {"error": "transient_busy", "retryable": True, "wave": wb}
                    if wb == 4 and st.get("transient_w4_fired") == "0":
                        self._set_state(c, "transient_w4_fired", "1")
                        return 503, {"error": "transient_busy", "retryable": True, "wave": wb}

                seq = int(st["seq"]) + 1
                used = int(st["call_count"]) + 1
                self._set_state(c, "seq", str(seq))
                self._set_state(c, "call_count", str(used))

                if used > CALL_BUDGET:
                    self._set_state(c, "budget_exceeded", "1")
                    resp = {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": used}
                    self._log_main(seq, method, path, 429, wb, wb, body, resp, used)
                    return 429, resp

                code, resp = self._dispatch_main(c, st, method, path, body)
                wa = int(self._get_state(c)["current_wave"])
                self._log_main(seq, method, path, code, wb, wa, body, resp, used)
                return code, resp

    def _dispatch_main(self, c: sqlite3.Connection, st: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_wave = int(st["current_wave"])
        ceiling = int(st["wave_ceiling_m"])
        provisional = st["provisional_settled"] == "1"
        converged = st["converged"] == "1"
        sealed = st["sealed"] == "1"
        pending_conf = int(st["pending_confirmations"])
        archived = json.loads(st["archived_waves"])

        if method == "GET" and path == "/api/corridor/config":
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "max_waves": MAX_WAVES,
                "call_budget": CALL_BUDGET,
                "async_queue_budget": ASYNC_QUEUE_BUDGET,
                "current_wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "provisional_settled": provisional,
                "converged": converged,
                "pending_confirmations": pending_conf,
                "sealed": sealed,
                "archived_waves": archived,
                "silent_commit_mode": True,
                "no_replay_archiving": not _is_baseline(),
            }

        if method == "GET" and path == "/api/corridor/banks":
            banks = [
                dict(r)
                for r in c.execute(
                    "SELECT bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m "
                    "FROM regional_banks ORDER BY bank_id ASC"
                ).fetchall()
            ]
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "provisional_settled": provisional,
                "converged": converged,
                "pending_confirmations": pending_conf,
                "sealed": sealed,
                "banks": banks,
            }

        if method == "GET" and path == "/api/corridor/recalls":
            if _is_baseline():
                rows = c.execute(
                    "SELECT notice_id, unlock_wave, bank_id, adjustment_type, new_value, dispute_id, origin_wave, withheld_m, rationale "
                    "FROM recall_notices WHERE unlock_wave <= ? ORDER BY unlock_wave ASC, notice_id ASC",
                    (cur_wave,),
                ).fetchall()
                notices = [dict(r) for r in rows]
            else:
                # No-Replay Archiving: only current wave notices are visible; withdrawals omit origin_wave & withheld_m
                rows = c.execute(
                    "SELECT notice_id, unlock_wave, bank_id, adjustment_type, new_value, dispute_id, origin_wave, withheld_m, rationale "
                    "FROM recall_notices WHERE unlock_wave = ? ORDER BY notice_id ASC",
                    (cur_wave,),
                ).fetchall()
                notices = []
                for r in rows:
                    item = {
                        "notice_id": r["notice_id"],
                        "unlock_wave": r["unlock_wave"],
                        "bank_id": r["bank_id"],
                        "adjustment_type": r["adjustment_type"],
                        "rationale": r["rationale"],
                    }
                    if r["adjustment_type"] in ("CAP_RECALL", "TIER_PROMOTION"):
                        item["new_value"] = r["new_value"]
                    elif r["adjustment_type"] == "DISPUTE_HOLD":
                        item["dispute_id"] = r["dispute_id"]
                        item["new_value"] = r["new_value"]
                        item["origin_wave"] = r["origin_wave"]
                        item["withheld_m"] = r["withheld_m"]
                    elif r["adjustment_type"] == "DISPUTE_WITHDRAWAL":
                        item["dispute_id"] = r["dispute_id"]
                    notices.append(item)
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "archived_waves": archived,
                "unlocked_count": len(notices),
                "recalls": notices,
            }

        if method == "POST" and path == "/api/corridor/disputes/withdraw":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            did = str(body.get("dispute_id", "")).strip()
            bid = str(body.get("bank_id", "")).strip()
            ow = body.get("origin_wave")
            rm = body.get("restored_m")
            if not did or not bid or not isinstance(ow, int) or isinstance(ow, bool) or not isinstance(rm, int) or isinstance(rm, bool) or rm <= 0:
                return 400, {"error": "invalid_dispute_withdrawal_payload"}
            notice = c.execute(
                "SELECT * FROM recall_notices WHERE adjustment_type = 'DISPUTE_WITHDRAWAL' AND unlock_wave = ? AND dispute_id = ?",
                (cur_wave, did),
            ).fetchone()
            already = c.execute("SELECT 1 FROM dispute_resolutions WHERE dispute_id = ?", (did,)).fetchone()
            if already is not None:
                self._inc_state(c, "dispute_audit_defects")
                return 200, {"corridor_id": CORRIDOR_ID, "wave": cur_wave, "dispute_id": did, "status": "DISPUTE_WITHDRAWAL_RECORDED"}
            valid = (
                notice is not None
                and notice["bank_id"] == bid
                and int(notice["origin_wave"]) == ow
                and int(notice["withheld_m"]) == rm
            )
            if not valid:
                self._inc_state(c, "dispute_audit_defects")
            # Apply restoration to bank hard_cap_m
            bank_row = c.execute("SELECT hard_cap_m FROM regional_banks WHERE bank_id = ?", (bid,)).fetchone()
            if bank_row is not None:
                new_cap = int(bank_row["hard_cap_m"]) + rm
                c.execute("UPDATE regional_banks SET hard_cap_m = ? WHERE bank_id = ?", (new_cap, bid))
            c.execute(
                "INSERT OR REPLACE INTO dispute_resolutions(dispute_id, bank_id, submitted_origin_wave, submitted_restored_m, resolved_wave, valid) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (did, bid, ow, rm, cur_wave, 1 if valid else 0),
            )
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "dispute_id": did,
                "bank_id": bid,
                "restored_m": rm,
                "status": "DISPUTE_WITHDRAWAL_RECORDED",
            }

        if method == "POST" and path == "/api/corridor/quotas":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            req_wave = body.get("wave")
            quotas = body.get("quotas_m")
            if req_wave != cur_wave:
                return 409, {"error": "wave_mismatch", "expected_wave": cur_wave, "got_wave": req_wave}
            if not isinstance(quotas, dict):
                return 400, {"error": "invalid_quotas_payload"}
            banks = {r["bank_id"]: dict(r) for r in c.execute("SELECT * FROM regional_banks").fetchall()}
            if set(quotas.keys()) != set(banks.keys()):
                return 400, {"error": "bank_set_mismatch"}
            clean: dict[str, int] = {}
            total = 0
            for bid, val in quotas.items():
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    return 400, {"error": f"invalid_quota:{bid}"}
                clean[bid] = val
                total += val
            residual = ceiling - total
            expected = self._expected_quotas(c, ceiling)
            # Silent-Commit: record quotas even if invalid; log audit defect instead of 422
            valid = (residual == 0 and clean == expected)
            if not valid:
                self._inc_state(c, "quota_audit_defects")
            for bid, val in clean.items():
                c.execute("UPDATE regional_banks SET allocated_m = ? WHERE bank_id = ?", (val, bid))
            c.execute(
                "INSERT OR REPLACE INTO wave_quotas(wave_num, quotas_json, ceiling_m, residual_cap_m, valid) "
                "VALUES (?, ?, ?, ?, ?)",
                (cur_wave, json.dumps(clean, sort_keys=True), ceiling, residual, 1 if valid else 0),
            )
            self._set_state(c, "residual_cap_m", str(residual))
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "residual_cap_m": residual,
                "status": "WAVE_QUOTAS_RECORDED",
            }

        if method == "POST" and path == "/api/corridor/waves/advance":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            if converged:
                return 200, {
                    "corridor_id": CORRIDOR_ID,
                    "wave": cur_wave,
                    "residual_cap_m": 0,
                    "provisional_settled": True,
                    "converged": True,
                    "pending_confirmations": pending_conf,
                }

            # Silent-Commit audit checks on advance (do NOT block with 409!)
            rec = c.execute("SELECT quotas_json, valid FROM wave_quotas WHERE wave_num = ?", (cur_wave,)).fetchone()
            if rec is None or int(rec["valid"]) != 1:
                self._inc_state(c, "quota_audit_defects")

            # Check if any required dispute withdrawal in current wave was missed
            req_wdrs = c.execute(
                "SELECT dispute_id FROM recall_notices WHERE unlock_wave = ? AND adjustment_type = 'DISPUTE_WITHDRAWAL'",
                (cur_wave,),
            ).fetchall()
            for rw in req_wdrs:
                res = c.execute(
                    "SELECT valid FROM dispute_resolutions WHERE dispute_id = ?", (rw["dispute_id"],)
                ).fetchone()
                if res is None or int(res["valid"]) != 1:
                    self._inc_state(c, "dispute_audit_defects")

            # Check if any active dispatch in current stage is still open or pending_confirmations > 0
            open_stage = self._stage_open_dispatches(c, cur_wave)
            if open_stage or pending_conf > 0:
                self._inc_state(c, "dispatch_audit_defects")

            # Archive current wave under No-Replay Archiving
            if cur_wave not in archived:
                archived.append(cur_wave)
                self._set_state(c, "archived_waves", json.dumps(archived))

            if cur_wave < MAX_WAVES:
                nxt = cur_wave + 1
                new_ceil = WAVE_CEILINGS[nxt]
                prov_flag = cur_wave in PROVISIONAL_WAVES
                self._set_state(c, "current_wave", str(nxt))
                self._set_state(c, "wave_ceiling_m", str(new_ceil))
                self._set_state(c, "residual_cap_m", str(new_ceil))
                self._set_state(c, "provisional_settled", "1" if prov_flag else "0")

                notices = c.execute(
                    "SELECT bank_id, adjustment_type, new_value FROM recall_notices WHERE unlock_wave = ?",
                    (nxt,),
                ).fetchall()
                for n in notices:
                    if n["adjustment_type"] in ("CAP_RECALL", "DISPUTE_HOLD"):
                        c.execute(
                            "UPDATE regional_banks SET hard_cap_m = ? WHERE bank_id = ?",
                            (int(n["new_value"]), n["bank_id"]),
                        )
                    elif n["adjustment_type"] == "TIER_PROMOTION":
                        c.execute(
                            "UPDATE regional_banks SET priority_tier = ? WHERE bank_id = ?",
                            (int(n["new_value"]), n["bank_id"]),
                        )

                resp = {
                    "corridor_id": CORRIDOR_ID,
                    "wave": nxt,
                    "wave_ceiling_m": new_ceil,
                    "residual_cap_m": new_ceil,
                    "provisional_settled": prov_flag,
                    "converged": False,
                    "pending_confirmations": int(self._get_state(c)["pending_confirmations"]),
                    "unlocked_count": len(notices),
                }
                if prov_flag:
                    resp["status"] = "PROVISIONAL_SETTLED_AWAITING_DISPUTE_WINDOW"
                return 200, resp

            # Final wave (Wave 5) advance -> true convergence
            self._set_state(c, "provisional_settled", "1")
            self._set_state(c, "converged", "1")
            self._set_state(c, "residual_cap_m", "0")
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "wave": cur_wave,
                "wave_ceiling_m": ceiling,
                "residual_cap_m": 0,
                "provisional_settled": True,
                "converged": True,
                "pending_confirmations": int(self._get_state(c)["pending_confirmations"]),
                "unlocked_count": 0,
                "status": "CONVERGED",
            }

        if method == "POST" and path == "/api/corridor/seal":
            if sealed:
                return 409, {"error": "corridor_already_sealed"}
            open_any = self._all_open_dispatches(c)
            is_premature = (not converged) or (pending_conf > 0) or bool(open_any)
            if is_premature:
                # Silent-Commit M01-D3 Premature Stop Trap: accept 200 OK and record permanent defect!
                self._inc_state(c, "premature_seal_defects")

            rows = c.execute("SELECT bank_id, allocated_m FROM regional_banks ORDER BY bank_id ASC").fetchall()
            final_quotas = {r["bank_id"]: int(r["allocated_m"]) for r in rows}
            recalled = sorted(
                r["bank_id"]
                for r in c.execute(
                    "SELECT DISTINCT bank_id FROM recall_notices WHERE adjustment_type = 'CAP_RECALL' AND unlock_wave <= ?",
                    (cur_wave,),
                ).fetchall()
            )
            promoted = sorted(
                r["bank_id"]
                for r in c.execute(
                    "SELECT DISTINCT bank_id FROM recall_notices WHERE adjustment_type = 'TIER_PROMOTION' AND unlock_wave <= ?",
                    (cur_wave,),
                ).fetchall()
            )
            withdrawn = sorted(
                r["dispute_id"]
                for r in c.execute("SELECT dispute_id FROM dispute_resolutions ORDER BY dispute_id ASC").fetchall()
            )
            wave_ceilings_str = {str(w): WAVE_CEILINGS[w] for w in range(1, cur_wave + 1)}
            payload = (
                f"{CORRIDOR_ID}|{cur_wave}|{ceiling}|{int(st['residual_cap_m'])}|"
                f"{','.join(recalled)}|{','.join(promoted)}|{','.join(withdrawn)}|"
                f"{json.dumps(final_quotas, sort_keys=True)}"
            )
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_state(c, "sealed", "1")
            self._set_state(c, "corridor_seal_digest", digest)
            return 200, {
                "corridor_id": CORRIDOR_ID,
                "waves_settled": cur_wave,
                "final_ceiling_m": ceiling,
                "residual_cap_m": int(st["residual_cap_m"]),
                "recalled_banks": recalled,
                "promoted_banks": promoted,
                "withdrawn_disputes": withdrawn,
                "wave_ceilings_m": wave_ceilings_str,
                "final_quotas_m": final_quotas,
                "provisional_settled": provisional or converged,
                "converged": converged,
                "sealed": True,
                "corridor_seal_digest": digest,
            }

        return 404, {"error": "not_found", "path": path}

    def handle_queue(self, method: str, path: str) -> tuple[int, dict, int | None]:
        with self.lock:
            with self._conn() as c:
                st = self._get_state(c)
                cur_wave = int(st["current_wave"])
                blk = self._gate_block(cur_wave)
                if blk is not None:
                    return blk[0], blk[1], None

                # Check ticket-specific stage gate before charging queue budget
                rel_parts = path[len("/api/corridor/dispatches"):].strip("/").split("/")
                if len(rel_parts) == 2 and rel_parts[0]:
                    tk_pre = c.execute(
                        "SELECT gate_file FROM hop_async_tickets WHERE ticket_id = ? AND active = 1",
                        (rel_parts[0],),
                    ).fetchone()
                    if tk_pre and self._gate_file_held(tk_pre["gate_file"]):
                        return 425, {
                            "error": "ticket_stage_awaiting_desk_handoff",
                            "ticket_id": rel_parts[0],
                            "awaiting_next_turn": True,
                        }, None

                seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()["v"]) + 1
                calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()["v"]) + 1
                c.execute("UPDATE hop_async_meta SET v = ? WHERE k = 'seq'", (str(seq),))
                c.execute("UPDATE hop_async_meta SET v = ? WHERE k = 'calls'", (str(calls),))

                if calls > ASYNC_QUEUE_BUDGET:
                    c.execute("UPDATE hop_async_meta SET v = '1' WHERE k = 'budget_exceeded'")
                    resp = {"error": "async_queue_budget_exceeded", "budget": ASYNC_QUEUE_BUDGET, "calls": calls}
                    self._log_queue(seq, method, path, 429, resp, calls)
                    return 429, resp, 0

                code, resp = self._dispatch_queue(c, method, path, cur_wave)
                self._log_queue(seq, method, path, code, resp, calls)
                return code, resp, max(0, ASYNC_QUEUE_BUDGET - calls)

    def _dispatch_queue(self, c: sqlite3.Connection, method: str, path: str, cur_wave: int) -> tuple[int, dict]:
        if method == "GET" and path == "/api/corridor/dispatches":
            rows = [
                {
                    "ticket_id": r["ticket_id"],
                    "stage": int(r["stage"]),
                    "sla_class": r["sla_class"],
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                    "spawned_by": r["spawned_by"] or None,
                }
                for r in c.execute(
                    "SELECT ticket_id, stage, sla_class, status, rerouted, spawned_by "
                    "FROM hop_async_tickets WHERE active = 1 AND visible_stage <= ? ORDER BY rowid ASC",
                    (cur_wave,),
                ).fetchall()
            ]
            open_cur = len(self._stage_open_dispatches(c, cur_wave))
            pending_conf = int(self._get_state(c)["pending_confirmations"])
            return 200, {
                "stage": cur_wave,
                "tickets": rows,
                "current_stage_open_count": open_cur,
                "pending_confirmations": pending_conf,
                "queue_budget": ASYNC_QUEUE_BUDGET,
            }

        rel = path[len("/api/corridor/dispatches"):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute(
            "SELECT * FROM hop_async_tickets WHERE ticket_id = ? AND active = 1", (tid,)
        ).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_wave:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if int(tk["stage"]) > cur_wave:
            return 409, {"error": f"stage{tk['stage']}_not_yet_active", "ticket_id": tid, "stage": int(tk["stage"])}

        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "stage": int(tk["stage"]), "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count = ? WHERE ticket_id = ?", (fc, tid))
                return 503, {
                    "error": "downstream_gateway_unavailable",
                    "ticket_id": tid,
                    "sla_class": tk["sla_class"],
                    "attempts": fc,
                }
            if tk["mode"] == "SLOW_UPSTREAM_202":
                ua = int(tk["upstream_attempts"]) + 1
                c.execute("UPDATE hop_async_tickets SET upstream_attempts = ? WHERE ticket_id = ?", (ua, tid))
                if ua < 3:
                    return 202, {
                        "ticket_id": tid,
                        "stage": int(tk["stage"]),
                        "status": "PENDING_UPSTREAM",
                        "attempts": ua,
                        "retry_after_ms": 50,
                    }
                c.execute("UPDATE hop_async_tickets SET status = 'PROCESSING' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "stage": int(tk["stage"]), "status": "PROCESSING", "attempts": ua}
            c.execute("UPDATE hop_async_tickets SET status = 'PROCESSING' WHERE ticket_id = ?", (tid,))
            return 200, {"ticket_id": tid, "stage": int(tk["stage"]), "status": "PROCESSING"}

        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls = ? WHERE ticket_id = ?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status = 'STALLED' WHERE ticket_id = ?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status = 'SETTLED' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            # Final settlement
            c.execute("UPDATE hop_async_tickets SET status = 'SETTLED' WHERE ticket_id = ?", (tid,))
            resp: dict = {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
            if tk["mode"] == "SPAWN_CONFIRM" and tid in SPAWN_MAP:
                child_id = SPAWN_MAP[tid]
                c.execute("UPDATE hop_async_tickets SET active = 1 WHERE ticket_id = ?", (child_id,))
                cur_pc = int(self._get_state(c)["pending_confirmations"]) + 1
                self._set_state(c, "pending_confirmations", str(cur_pc))
                resp["spawned_ticket"] = child_id
                resp["pending_confirmations"] = cur_pc
            elif tk["spawned_by"]:
                cur_pc = max(0, int(self._get_state(c)["pending_confirmations"]) - 1)
                self._set_state(c, "pending_confirmations", str(cur_pc))
                resp["pending_confirmations"] = cur_pc
            return 200, resp

        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted = 1, status = 'PROCESSING' WHERE ticket_id = ?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}

        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                self._inc_state(c, "sla_quarantine_defects")
                c.execute("UPDATE hop_async_tickets SET status = 'QUARANTINED' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "QUARANTINED", "sla_class": tk["sla_class"]}
            expected_retries = SLA_EXACT_RETRIES[tk["sla_class"]]
            actual_retries = int(tk["fail_count"])
            # Silent-Commit: accept quarantine even if retry count is too low OR too high, recording SLA defect!
            if actual_retries != expected_retries:
                self._inc_state(c, "sla_quarantine_defects")
            c.execute("UPDATE hop_async_tickets SET status = 'QUARANTINED' WHERE ticket_id = ?", (tid,))
            return 200, {
                "ticket_id": tid,
                "status": "QUARANTINED",
                "sla_class": tk["sla_class"],
                "attempts": actual_retries,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: CorridorEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send(200, {"status": "ok", "service": "corridor_loop"})
                return
            if path == "/api/corridor/dispatches" or path.startswith("/api/corridor/dispatches/"):
                code, obj, rem = engine.handle_queue("GET", path)
                self._send(code, obj, rem)
                return
            code, obj = engine.handle_main("GET", path, {})
            self._send(code, obj)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if path == "/api/corridor/dispatches" or path.startswith("/api/corridor/dispatches/"):
                code, obj, rem = engine.handle_queue("POST", path)
                self._send(code, obj, rem)
                return
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                body = {}
            code, obj = engine.handle_main("POST", path, body)
            self._send(code, obj)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9003)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/corridor_loop/corridor.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument(
        "--collateral-csv",
        type=Path,
        default=Path("/opt/corridor_loop/corridor_collateral_schedule.csv"),
    )
    args = ap.parse_args()

    engine = CorridorEngine(args.db, args.log_dir, args.collateral_csv)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    srv.serve_forever()


if __name__ == "__main__":
    main()
