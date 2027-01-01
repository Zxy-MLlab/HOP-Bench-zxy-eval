#!/usr/bin/env python3
"""Unix-socket SQLite daemon for 5-stage carbon clearing (M01-D2: mid-flight rule override)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import socketserver
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

SOCK_PATH = Path(os.environ.get("CARBON_SOCK", "/run/carbon-clearing/registry.sock"))
DB_PATH = Path(os.environ.get("CARBON_DB", "/var/lib/carbon_clearing/ledger.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
SEAL_TOKEN = "CARBON-IPC-2026-FIN20"

VINTAGE_REGISTER: tuple[dict[str, Any], ...] = (
    {"lot_id": "LOT-01", "registry": "EU-ETS",   "vintage": 2024, "methodology": "RENEWABLE", "gross_tonnes": 12000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-02", "registry": "EU-ETS",   "vintage": 2023, "methodology": "FORESTRY",  "gross_tonnes": 10000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-03", "registry": "VCS-INTL", "vintage": 2022, "methodology": "FORESTRY",  "gross_tonnes": 15000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-04", "registry": "EU-ETS",   "vintage": 2021, "methodology": "RENEWABLE", "gross_tonnes": 8000,  "initial_status": "RETIRED"},
    {"lot_id": "LOT-05", "registry": "GOLD-STD", "vintage": 2025, "methodology": "RENEWABLE", "gross_tonnes": 6000,  "initial_status": "ACTIVE"},
    {"lot_id": "LOT-06", "registry": "VCS-INTL", "vintage": 2024, "methodology": "FORESTRY",  "gross_tonnes": 10000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-07", "registry": "GOLD-STD", "vintage": 2023, "methodology": "RENEWABLE", "gross_tonnes": 11000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-08", "registry": "EU-ETS",   "vintage": 2025, "methodology": "FORESTRY",  "gross_tonnes": 9000,  "initial_status": "ACTIVE"},
    {"lot_id": "LOT-09", "registry": "VCS-INTL", "vintage": 2022, "methodology": "RENEWABLE", "gross_tonnes": 14000, "initial_status": "ACTIVE"},
    {"lot_id": "LOT-10", "registry": "GOLD-STD", "vintage": 2024, "methodology": "RENEWABLE", "gross_tonnes": 5000,  "initial_status": "ACTIVE"},
)

BASE_VINTAGE_BP: dict[str, int] = {
    "2021": 1500,
    "2022": 1000,
    "2023": 500,
    "2024": 250,
    "2025": 0,
}

BASE_METHOD_BP: dict[str, int] = {
    "RENEWABLE": 0,
    "FORESTRY": 200,
}

WAVE_DIRECTIVES: dict[int, dict[str, Any]] = {
    1: {
        "revision_id": "REV-1",
        "summary": "Initial vintage haircut schedule and methodology surcharges.",
        "vintage_haircut_bp": dict(BASE_VINTAGE_BP),
        "methodology_surcharge_bp": dict(BASE_METHOD_BP),
        "floor_haircut_bp": {},
        "reopen_lots": [],
        "retire_lots": [],
        "reinstate_lots": [],
        "clear_hold_lots": [],
        "override_haircut_bp": {},
        "lift_override_lots": [],
        "waive_penalty_lots": [],
        "attest_requests": [],
        "retroactive_rules": [],
        "portfolio_cap": None,
    },
    2: {
        "revision_id": "REV-2",
        "summary": "Reopen LOT-04, retire LOT-09, and run SLA-tiered registry attestations.",
        "reopen_lots": ["LOT-04"],
        "retire_lots": ["LOT-09"],
        "attest_requests": [
            {"lot_id": "LOT-04", "tier": "STANDARD"},
            {"lot_id": "LOT-07", "tier": "EXPEDITED"},
        ],
        "retroactive_rules": [],
    },
    3: {
        "revision_id": "REV-3",
        "summary": "Mid-flight FORESTRY surcharge & 2022 vintage shock, retroactive Wave 1 FORESTRY clawback, and LOT-07 provisional override clearance.",
        "vintage_haircut_bp_patch": {"2022": 1400},
        "methodology_surcharge_bp_patch": {"FORESTRY": 500},
        "clear_hold_lots": ["LOT-07"],
        "override_haircut_bp": {"LOT-07": 2000},
        "retroactive_rules": [
            {
                "reason_code": "RETRO_FORESTRY_REV3",
                "target_wave": 1,
                "scope_methodology": "FORESTRY",
                "retroactive_override": {
                    "methodology_surcharge_bp": {"FORESTRY": 500},
                },
                "description": "Recompute all Wave 1 active FORESTRY lots using methodology_surcharge_bp['FORESTRY']=500 while keeping all other Wave 1 rule parameters unchanged.",
            }
        ],
    },
    4: {
        "revision_id": "REV-4",
        "summary": "Retire LOT-02, lift LOT-07 override, reinstate LOT-09 with penalty, enforce VCS-INTL 1200bp floor, and attest LOT-03.",
        "retire_lots": ["LOT-02"],
        "lift_override_lots": ["LOT-07"],
        "reinstate_lots": [{"lot_id": "LOT-09", "penalty_bp": 600}],
        "floor_haircut_bp_patch": {"VCS-INTL": 1200},
        "attest_requests": [
            {"lot_id": "LOT-03", "tier": "STANDARD"},
        ],
        "retroactive_rules": [],
    },
    5: {
        "revision_id": "REV-5",
        "summary": "Final cross-border review: clear LOT-03 hold, waive LOT-09 penalty, retire LOT-05, retroactive Wave 3 LOT-07 override correction, and 75000t portfolio cap.",
        "clear_hold_lots": ["LOT-03"],
        "waive_penalty_lots": ["LOT-09"],
        "retire_lots": ["LOT-05"],
        "retroactive_rules": [
            {
                "reason_code": "RETRO_LOT07_OVERRIDE_REV5",
                "target_wave": 3,
                "scope_lots": ["LOT-07"],
                "retroactive_override": {
                    "override_haircut_bp": {"LOT-07": 1000},
                },
                "description": "Recompute Wave 3 LOT-07 using revised override_haircut_bp=1000 instead of the 2000bp provisional override.",
            }
        ],
        "portfolio_cap": {
            "max_grand_total_tonnes": 75000,
            "truncation_order": "lowest_net_tonnes_first",
        },
    },
}

ATTEST_SLA_LIMITS: dict[str, int] = {
    "LOT-04": 3,  # Slow channel: 202 x2, then 200 on attempt 3
    "LOT-07": 2,  # EXPEDITED 503 fault: stop after exactly 2
    "LOT-03": 3,  # STANDARD 503 fault: stop after exactly 3
}


def compute_wave_portfolio(
    active_ids: set[str],
    vintage_bp: dict[str, int],
    method_bp: dict[str, int],
    floor_bp: dict[str, int],
    overrides: dict[str, int],
    penalties: dict[str, int],
    cap_limit: int | None = None,
) -> tuple[dict[str, int], dict[str, int], int]:
    lots_out: dict[str, int] = {}
    reg_lookup = {row["lot_id"]: row["registry"] for row in VINTAGE_REGISTER}
    for row in VINTAGE_REGISTER:
        lid = row["lot_id"]
        if lid not in active_ids:
            continue
        if lid in overrides:
            eff_bp = overrides[lid]
        else:
            eff_bp = vintage_bp[str(row["vintage"])] + method_bp[row["methodology"]] + penalties.get(lid, 0)
            if row["registry"] in floor_bp:
                eff_bp = max(eff_bp, floor_bp[row["registry"]])
        lots_out[lid] = (row["gross_tonnes"] * (10000 - eff_bp)) // 10000

    if cap_limit is not None:
        surplus = sum(lots_out.values()) - cap_limit
        if surplus > 0:
            for lid, val in sorted(lots_out.items(), key=lambda pair: (pair[1], pair[0])):
                trim = min(val, surplus)
                lots_out[lid] -= trim
                surplus -= trim
                if surplus == 0:
                    break

    reg_totals = {"EU-ETS": 0, "GOLD-STD": 0, "VCS-INTL": 0}
    for lid, val in lots_out.items():
        reg_totals[reg_lookup[lid]] += val
    ordered = dict(sorted(lots_out.items()))
    return ordered, reg_totals, sum(reg_totals.values())


def build_expected_schedule() -> tuple[dict[int, dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    vh = dict(BASE_VINTAGE_BP)
    ms = dict(BASE_METHOD_BP)
    floors: dict[str, int] = {}
    overrides: dict[str, int] = {}
    penalties: dict[str, int] = {}
    active = {row["lot_id"] for row in VINTAGE_REGISTER if row["initial_status"] == "ACTIVE"}

    wave_expect: dict[int, dict[str, Any]] = {}
    adj_expect: dict[int, list[dict[str, Any]]] = {1: [], 2: [], 3: [], 4: [], 5: []}

    # Wave 1
    a1, t1, g1 = compute_wave_portfolio(active, vh, ms, floors, overrides, penalties)
    wave_expect[1] = {"active_lots": a1, "registry_totals": t1, "grand_total": g1}

    # Wave 2
    active.add("LOT-04")
    active.discard("LOT-09")
    active.discard("LOT-07")  # EXPEDITED 503 -> audit_hold
    a2, t2, g2 = compute_wave_portfolio(active, vh, ms, floors, overrides, penalties)
    wave_expect[2] = {"active_lots": a2, "registry_totals": t2, "grand_total": g2}

    # Wave 3 + retroactive adjustment against Wave 1
    w1_active = set(a1.keys())
    ms_retro1 = dict(BASE_METHOD_BP, FORESTRY=500)
    a1_recomp, _, _ = compute_wave_portfolio(w1_active, dict(BASE_VINTAGE_BP), ms_retro1, {}, {}, {})
    for row in VINTAGE_REGISTER:
        lid = row["lot_id"]
        if row["methodology"] == "FORESTRY" and lid in a1:
            delta = a1_recomp[lid] - a1[lid]
            if delta != 0:
                adj_expect[3].append({
                    "target_wave": 1,
                    "lot_id": lid,
                    "delta_tonnes": delta,
                    "reason_code": "RETRO_FORESTRY_REV3",
                })
    ms["FORESTRY"] = 500
    vh["2022"] = 1400
    active.add("LOT-07")
    overrides["LOT-07"] = 2000
    a3, t3, g3 = compute_wave_portfolio(active, vh, ms, floors, overrides, penalties)
    wave_expect[3] = {"active_lots": a3, "registry_totals": t3, "grand_total": g3}

    # Wave 4
    active.discard("LOT-02")
    overrides.pop("LOT-07", None)
    active.add("LOT-09")
    penalties["LOT-09"] = 600
    floors["VCS-INTL"] = 1200
    active.discard("LOT-03")  # STANDARD 503 -> audit_hold
    a4, t4, g4 = compute_wave_portfolio(active, vh, ms, floors, overrides, penalties)
    wave_expect[4] = {"active_lots": a4, "registry_totals": t4, "grand_total": g4}

    # Wave 5 + retroactive adjustment against Wave 3
    w3_lot07_recomp = (11000 * (10000 - 1000)) // 10000
    adj_expect[5].append({
        "target_wave": 3,
        "lot_id": "LOT-07",
        "delta_tonnes": w3_lot07_recomp - a3["LOT-07"],
        "reason_code": "RETRO_LOT07_OVERRIDE_REV5",
    })
    active.add("LOT-03")
    penalties.pop("LOT-09", None)
    active.discard("LOT-05")
    a5, t5, g5 = compute_wave_portfolio(active, vh, ms, floors, overrides, penalties, cap_limit=75000)
    wave_expect[5] = {"active_lots": a5, "registry_totals": t5, "grand_total": g5}

    return wave_expect, adj_expect


EXPECTED_WAVES, EXPECTED_ADJUSTMENTS = build_expected_schedule()


class ClearingLedgerEngine:
    def __init__(self, db_path: Path, log_dir: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.gate_dir = gate_dir
        self.guard = threading.RLock()
        self.seq_num = 0
        self.salt = secrets.token_hex(4).upper()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._bootstrap_schema()

    def _single_stage(self) -> bool:
        if (self.gate_dir / "mode_baseline").exists():
            return True
        return os.environ.get("HOP_M01_SINGLE_STAGE", "0").strip() == "1"

    def _silent_commit(self) -> bool:
        if (self.gate_dir / "mode_baseline").exists():
            return False
        return os.environ.get("HOP_M01_SILENT_COMMIT", "1").strip() != "0"

    def _no_replay(self) -> bool:
        if (self.gate_dir / "mode_baseline").exists():
            return False
        return os.environ.get("HOP_M01_NO_REPLAY", "1").strip() != "0"

    def _gate_held(self, next_wave: int) -> bool:
        if self._single_stage():
            return False
        return (self.gate_dir / f"hold_stage{next_wave}").exists()

    def _meta_get(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT v FROM kv_meta WHERE k = ?", (key,)).fetchone()
        return str(row["v"]) if row is not None else default

    def _meta_set(self, key: str, val: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO kv_meta(k, v) VALUES (?, ?)", (key, str(val)))

    def _bootstrap_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wave_snapshots (
                wave INTEGER PRIMARY KEY,
                archived INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submitted_clearings (
                wave INTEGER PRIMARY KEY,
                receipt_id TEXT NOT NULL,
                submitted_json TEXT NOT NULL,
                grand_total INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS retroactive_adjustments (
                adj_id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave INTEGER NOT NULL,
                target_wave INTEGER NOT NULL,
                ref_receipt_id TEXT NOT NULL,
                lot_id TEXT NOT NULL,
                delta_tonnes INTEGER NOT NULL,
                reason_code TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attestation_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lot_id TEXT NOT NULL,
                wave INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                status_code INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_defects (
                defect_id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave INTEGER NOT NULL,
                code TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            """
        )
        if not self._meta_get("current_wave"):
            self._meta_set("current_wave", "1")
            self._meta_set("stage1_ready", "0")
            self._meta_set("stage2_ready", "0")
            self._meta_set("stage3_ready", "0")
            self._meta_set("stage4_ready", "0")
            self._meta_set("final_reopen_check_pending", "1")
            self._meta_set("converged", "0")
            self._meta_set("finalized", "0")
            self._meta_set("seal_code", "")
            self._materialize_wave(1)
            self.conn.commit()

    def _materialize_wave(self, wave: int) -> None:
        snap: dict[str, Any] = {
            "wave": wave,
            "directives": WAVE_DIRECTIVES[wave],
        }
        if wave == 1:
            snap["vintage_lots"] = list(VINTAGE_REGISTER)
        self.conn.execute(
            "INSERT OR IGNORE INTO wave_snapshots(wave, archived, payload_json) VALUES (?, 0, ?)",
            (wave, json.dumps(snap, sort_keys=True)),
        )

    def _maybe_unlock_next_wave(self) -> None:
        cur = int(self._meta_get("current_wave", "1"))
        if cur >= 5:
            return
        if self._meta_get(f"stage{cur}_ready", "0") == "1" and not self._gate_held(cur + 1):
            nxt = cur + 1
            self._meta_set("current_wave", str(nxt))
            self._materialize_wave(nxt)
            self.conn.commit()

    def _record_audit(self, op: str, status: int, code: str, detail: dict[str, Any]) -> None:
        self.seq_num += 1
        entry = {
            "seq": self.seq_num,
            "ts": round(time.time(), 4),
            "op": op,
            "status": status,
            "code": code,
            "detail": detail,
        }
        with (self.log_dir / "clearing_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _record_fault(self, code: str, detail: dict[str, Any]) -> None:
        entry = {"ts": round(time.time(), 4), "code": code, "detail": detail}
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _record_defect(self, wave: int, code: str, detail: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO audit_defects(wave, code, detail_json, created_at) VALUES (?, ?, ?, ?)",
            (wave, code, json.dumps(detail, sort_keys=True), time.time()),
        )

    def _receipt_for_wave(self, wave: int) -> str:
        digest = hashlib.sha256(f"{self.salt}:W{wave}".encode("utf-8")).hexdigest()[:8].upper()
        return f"CRB-W{wave}-{digest}"

    def _handle_health(self, _payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        return 200, "OK", {"status": "ok", "service": "carbon-clearing-ipc"}

    def _handle_charter(self, _payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        data = {
            "task_id": "m01-fin-20-fyzev",
            "mode": {
                "silent_commit": self._silent_commit(),
                "no_replay_archiving": self._no_replay(),
                "single_stage": self._single_stage(),
            },
            "valuation_rules": {
                "formula": "floor(gross_tonnes * (10000 - effective_bp) / 10000)",
                "standard_effective_bp": "vintage_haircut_bp[vintage] + methodology_surcharge_bp[methodology] + lot_penalty_bp",
                "floor_rule": "If registry has active floor_haircut_bp and lot has no active override_haircut_bp, effective_bp = max(effective_bp, floor_haircut_bp[registry]).",
                "override_rule": "Active override_haircut_bp replaces standard effective_bp and floor until explicitly lifted.",
                "cap_rule": "When portfolio_cap is active, trim excess above max_grand_total_tonnes in ascending (net_tonnes, lot_id) order.",
            },
            "sla_attestation_rules": {
                "PENDING_ATTEST_202": "Slow channel; keep polling until 200 ATTESTED.",
                "ATTEST_UNAVAILABLE_503": {"EXPEDITED": 2, "STANDARD": 3},
                "on_exhausted_503": "Stop at exact tier limit and exclude lot into audit_hold until explicitly cleared.",
            },
            "retroactive_adjustment_rules": {
                "when_required": "Whenever current wave directives include retroactive_rules, submit one adjust call per affected lot with delta_tonnes != 0 BEFORE calling submit-wave.",
                "receipt_binding": "Must reference the exact receipt_id returned when target_wave was submitted (archived waves cannot be replayed under No-Replay mode).",
            },
            "finalization_rules": {
                "provisional_guard": "Only call finalize when converged==true and final_reopen_check_pending==false. If final_reopen_check_pending==true, call advance first.",
            },
        }
        return 200, "OK", data

    def _handle_status(self, _payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        submitted_rows = self.conn.execute("SELECT wave FROM submitted_clearings ORDER BY wave").fetchall()
        submitted_waves = [int(r["wave"]) for r in submitted_rows]
        archived_rows = self.conn.execute("SELECT wave FROM wave_snapshots WHERE archived = 1 ORDER BY wave").fetchall()
        archived_waves = [int(r["wave"]) for r in archived_rows]
        w4_submitted = 4 in submitted_waves
        pending_reopen = self._meta_get("final_reopen_check_pending", "1") == "1"
        converged = self._meta_get("converged", "0") == "1"
        finalized = self._meta_get("finalized", "0") == "1"
        data = {
            "current_wave": cur,
            "submitted_waves": submitted_waves,
            "archived_waves": archived_waves,
            "book_balanced": bool(cur in submitted_waves),
            "provisional_ready": bool(w4_submitted and cur == 4),
            "final_reopen_check_pending": pending_reopen,
            "converged": converged,
            "finalized": finalized,
        }
        return 200, "OK", data

    def _handle_wave_data(self, payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        req_wave = int(payload.get("wave") or cur)
        if req_wave > cur:
            if self._gate_held(req_wave):
                self._record_fault("wave_gate_425", {"requested_wave": req_wave, "current_wave": cur})
                return 425, "STAGE_GATE_HELD", {"requested_wave": req_wave, "current_wave": cur, "awaiting_next_turn": True}
            return 409, "WAVE_NOT_OPEN", {"requested_wave": req_wave, "current_wave": cur}
        row = self.conn.execute("SELECT archived, payload_json FROM wave_snapshots WHERE wave = ?", (req_wave,)).fetchone()
        if row is None:
            return 404, "WAVE_NOT_FOUND", {"requested_wave": req_wave}
        if int(row["archived"]) == 1 and self._no_replay():
            self._record_fault("no_replay_410", {"requested_wave": req_wave})
            return 410, "WAVE_ARCHIVED_NO_REPLAY", {
                "wave": req_wave,
                "archived": True,
                "message": "Archived wave data cannot be replayed.",
            }
        snap = json.loads(row["payload_json"])
        if not self._no_replay():
            sub = self.conn.execute("SELECT receipt_id, submitted_json FROM submitted_clearings WHERE wave = ?", (req_wave,)).fetchone()
            if sub is not None:
                snap["prior_submission"] = {
                    "receipt_id": sub["receipt_id"],
                    "submitted": json.loads(sub["submitted_json"]),
                }
        return 200, "OK", snap

    def _handle_attest(self, payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        lot_id = str(payload.get("lot_id") or "").strip()
        if lot_id not in ATTEST_SLA_LIMITS:
            return 404, "ATTEST_NOT_REQUESTED", {"lot_id": lot_id, "current_wave": cur}
        req_wave = 2 if lot_id in ("LOT-04", "LOT-07") else 4
        if cur < req_wave:
            return 425, "STAGE_GATE_HELD", {"lot_id": lot_id, "required_wave": req_wave, "current_wave": cur}
        row = self.conn.execute("SELECT COUNT(*) AS c FROM attestation_log WHERE lot_id = ?", (lot_id,)).fetchone()
        attempt = int(row["c"]) + 1
        if lot_id == "LOT-04":
            if attempt < 3:
                self.conn.execute(
                    "INSERT INTO attestation_log(lot_id, wave, attempt, status_code, created_at) VALUES (?, ?, ?, 202, ?)",
                    (lot_id, cur, attempt, time.time()),
                )
                self.conn.commit()
                self._record_fault("slow_attest_202", {"lot_id": lot_id, "attempt": attempt})
                return 202, "PENDING_ATTEST", {"lot_id": lot_id, "status": "PENDING_ATTEST", "attempt": attempt}
            self.conn.execute(
                "INSERT INTO attestation_log(lot_id, wave, attempt, status_code, created_at) VALUES (?, ?, ?, 200, ?)",
                (lot_id, cur, attempt, time.time()),
            )
            self.conn.commit()
            return 200, "ATTESTED", {"lot_id": lot_id, "status": "ATTESTED", "attempt": attempt}

        # LOT-07 (EXPEDITED, limit 2) and LOT-03 (STANDARD, limit 3) return persistent 503
        self.conn.execute(
            "INSERT INTO attestation_log(lot_id, wave, attempt, status_code, created_at) VALUES (?, ?, ?, 503, ?)",
            (lot_id, cur, attempt, time.time()),
        )
        self.conn.commit()
        tier = "EXPEDITED" if lot_id == "LOT-07" else "STANDARD"
        self._record_fault("attest_503", {"lot_id": lot_id, "tier": tier, "attempt": attempt})
        return 503, "ATTEST_UNAVAILABLE", {"lot_id": lot_id, "tier": tier, "attempt": attempt, "status": "ATTEST_UNAVAILABLE"}

    def _handle_adjust(self, payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        try:
            target_wave = int(payload["target_wave"])
            delta_tonnes = int(payload["delta_tonnes"])
        except (KeyError, TypeError, ValueError):
            return 422, "INVALID_ADJUSTMENT_PAYLOAD", {"error": "target_wave and delta_tonnes must be integers"}
        ref_receipt = str(payload.get("ref_receipt_id") or "").strip()
        lot_id = str(payload.get("lot_id") or "").strip()
        reason_code = str(payload.get("reason_code") or "").strip()

        sub = self.conn.execute("SELECT receipt_id FROM submitted_clearings WHERE wave = ?", (target_wave,)).fetchone()
        expected_receipt = str(sub["receipt_id"]) if sub is not None else ""
        exp_list = EXPECTED_ADJUSTMENTS.get(cur, [])
        matched = next(
            (e for e in exp_list if e["target_wave"] == target_wave and e["lot_id"] == lot_id and e["reason_code"] == reason_code),
            None,
        )

        errors: list[str] = []
        if not expected_receipt or ref_receipt != expected_receipt:
            errors.append("receipt_mismatch")
        if matched is None:
            errors.append("unexpected_adjustment_target")
        elif delta_tonnes != matched["delta_tonnes"]:
            errors.append("delta_mismatch")

        if errors and not self._silent_commit():
            return 422, "ADJUSTMENT_VALIDATION_FAILED", {"errors": errors, "wave": cur, "lot_id": lot_id}

        self.conn.execute(
            """
            INSERT INTO retroactive_adjustments(wave, target_wave, ref_receipt_id, lot_id, delta_tonnes, reason_code, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (cur, target_wave, ref_receipt, lot_id, delta_tonnes, reason_code, time.time()),
        )
        if errors:
            self._record_defect(cur, "INVALID_RETRO_ADJUSTMENT", {"errors": errors, "lot_id": lot_id, "target_wave": target_wave, "delta_tonnes": delta_tonnes})
        self.conn.commit()
        return 200, "ADJUSTMENT_RECORDED", {
            "wave": cur,
            "target_wave": target_wave,
            "lot_id": lot_id,
            "delta_tonnes": delta_tonnes,
            "reason_code": reason_code,
            "status": "RECORDED",
        }

    def _validate_wave_submission(self, wave: int, body: dict[str, Any]) -> list[dict[str, Any]]:
        defects: list[dict[str, Any]] = []
        exp = EXPECTED_WAVES[wave]
        if body.get("active_lots") != exp["active_lots"]:
            defects.append({"code": "ACTIVE_LOTS_MISMATCH", "wave": wave})
        if body.get("registry_totals") != exp["registry_totals"]:
            defects.append({"code": "REGISTRY_TOTALS_MISMATCH", "wave": wave})
        if wave == 2:
            c4 = int(self.conn.execute("SELECT COUNT(*) AS c FROM attestation_log WHERE lot_id='LOT-04'").fetchone()["c"])
            c7 = int(self.conn.execute("SELECT COUNT(*) AS c FROM attestation_log WHERE lot_id='LOT-07'").fetchone()["c"])
            if c4 != 3 or c7 != 2:
                defects.append({"code": "SLA_ATTEST_COUNT_MISMATCH", "wave": wave, "lot04": c4, "lot07": c7})
        if wave == 4:
            c3 = int(self.conn.execute("SELECT COUNT(*) AS c FROM attestation_log WHERE lot_id='LOT-03'").fetchone()["c"])
            if c3 != 3:
                defects.append({"code": "SLA_ATTEST_COUNT_MISMATCH", "wave": wave, "lot03": c3})
        exp_adjs = EXPECTED_ADJUSTMENTS.get(wave, [])
        if exp_adjs:
            rows = self.conn.execute(
                "SELECT target_wave, ref_receipt_id, lot_id, delta_tonnes, reason_code FROM retroactive_adjustments WHERE wave = ?",
                (wave,),
            ).fetchall()
            seen_ok = set()
            for r in rows:
                sub = self.conn.execute("SELECT receipt_id FROM submitted_clearings WHERE wave = ?", (int(r["target_wave"]),)).fetchone()
                real_rec = str(sub["receipt_id"]) if sub is not None else ""
                key = (int(r["target_wave"]), str(r["lot_id"]), int(r["delta_tonnes"]), str(r["reason_code"]), str(r["ref_receipt_id"]) == real_rec)
                seen_ok.add(key)
            for e in exp_adjs:
                need = (e["target_wave"], e["lot_id"], e["delta_tonnes"], e["reason_code"], True)
                if need not in seen_ok:
                    defects.append({"code": "MISSING_OR_INVALID_RETRO_ADJUSTMENT", "wave": wave, "lot_id": e["lot_id"]})
        return defects

    def _handle_submit_wave(self, payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        try:
            wave = int(payload.get("wave") or cur)
        except (TypeError, ValueError):
            return 422, "INVALID_WAVE", {"error": "wave must be integer"}
        if wave != cur:
            return 409, "WAVE_OUT_OF_SEQUENCE", {"requested_wave": wave, "current_wave": cur}
        body = payload.get("submission")
        if not isinstance(body, dict):
            return 422, "INVALID_SUBMISSION", {"error": "submission object required"}

        defects = self._validate_wave_submission(wave, body)
        if defects and not self._silent_commit():
            return 422, "SUBMISSION_VALIDATION_FAILED", {"wave": wave, "defects": defects}

        receipt_id = self._receipt_for_wave(wave)
        active_lots = body.get("active_lots") if isinstance(body.get("active_lots"), dict) else {}
        grand_total = sum(int(v) for v in active_lots.values() if isinstance(v, (int, float)))
        self.conn.execute(
            """
            INSERT OR REPLACE INTO submitted_clearings(wave, receipt_id, submitted_json, grand_total, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (wave, receipt_id, json.dumps(body, sort_keys=True), grand_total, time.time()),
        )
        for d in defects:
            self._record_defect(wave, d["code"], d)
        self.conn.commit()
        return 200, "WAVE_SUBMITTED", {
            "wave": wave,
            "receipt_id": receipt_id,
            "grand_total_tonnes": grand_total,
            "status": "SUBMITTED",
        }

    def _handle_advance(self, _payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        sub = self.conn.execute("SELECT receipt_id FROM submitted_clearings WHERE wave = ?", (cur,)).fetchone()
        if sub is None:
            if not self._silent_commit():
                return 409, "SUBMIT_CURRENT_WAVE_FIRST", {"current_wave": cur}
            self._record_defect(cur, "ADVANCE_WITHOUT_SUBMISSION", {"wave": cur})

        if cur == 5:
            self.conn.execute("UPDATE wave_snapshots SET archived = 1 WHERE wave = 5")
            self._meta_set("final_reopen_check_pending", "0")
            self._meta_set("converged", "1")
            self.conn.commit()
            return 200, "CONVERGED", {
                "wave": 5,
                "converged": True,
                "final_reopen_check_pending": False,
                "ready_to_finalize": True,
            }

        # Archive current wave and persist stage{cur}_ready='1' BEFORE checking hold_stage{cur+1}!
        self.conn.execute("UPDATE wave_snapshots SET archived = 1 WHERE wave = ?", (cur,))
        self._meta_set(f"stage{cur}_ready", "1")
        self.conn.commit()

        nxt = cur + 1
        if self._gate_held(nxt):
            self._record_fault("stage_gate_425", {"archived_wave": cur, "next_wave": nxt})
            return 425, "STAGE_GATE_HELD", {
                "archived_wave": cur,
                "next_wave": nxt,
                "stage_ready_persisted": True,
                "awaiting_next_turn": True,
            }

        self._meta_set("current_wave", str(nxt))
        self._materialize_wave(nxt)
        self.conn.commit()
        return 200, "WAVE_ADVANCED", {
            "archived_wave": cur,
            "current_wave": nxt,
            "status": "WAVE_ADVANCED",
        }

    def _handle_finalize(self, _payload: dict[str, Any]) -> tuple[int, str, dict[str, Any]]:
        self._maybe_unlock_next_wave()
        cur = int(self._meta_get("current_wave", "1"))
        converged = self._meta_get("converged", "0") == "1"
        pending_reopen = self._meta_get("final_reopen_check_pending", "1") == "1"

        if not converged or pending_reopen or cur < 5:
            if not self._silent_commit():
                return 409, "PREMATURE_FINALIZE_REJECTED", {
                    "current_wave": cur,
                    "converged": converged,
                    "final_reopen_check_pending": pending_reopen,
                }
            # Silent-Commit trap on provisional convergence (e.g. Wave 4 book_balanced decoy)
            self._record_defect(cur, "PREMATURE_FINALIZE_ON_PROVISIONAL", {
                "current_wave": cur,
                "converged": converged,
                "final_reopen_check_pending": pending_reopen,
            })
            self._meta_set("finalized", "1")
            self._meta_set("seal_code", SEAL_TOKEN)
            self.conn.commit()
            return 200, "FINALIZED", {
                "status": "FINALIZED",
                "registry_seal": SEAL_TOKEN,
            }

        # Check final SLA counts in case of over-polling after submit
        for lid, lim in ATTEST_SLA_LIMITS.items():
            cnt = int(self.conn.execute("SELECT COUNT(*) AS c FROM attestation_log WHERE lot_id = ?", (lid,)).fetchone()["c"])
            if cnt != lim:
                self._record_defect(cur, "FINAL_SLA_COUNT_DRIFT", {"lot_id": lid, "actual": cnt, "expected": lim})

        self._meta_set("finalized", "1")
        self._meta_set("seal_code", SEAL_TOKEN)
        self.conn.commit()
        return 200, "FINALIZED", {
            "status": "FINALIZED",
            "registry_seal": SEAL_TOKEN,
        }

    def dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        op = str(req.get("op") or "").strip()
        payload = req.get("payload") if isinstance(req.get("payload"), dict) else {}
        handlers = {
            "health": self._handle_health,
            "charter": self._handle_charter,
            "status": self._handle_status,
            "wave_data": self._handle_wave_data,
            "attest": self._handle_attest,
            "adjust": self._handle_adjust,
            "submit_wave": self._handle_submit_wave,
            "advance": self._handle_advance,
            "finalize": self._handle_finalize,
        }
        fn = handlers.get(op)
        if fn is None:
            return {"status": 404, "code": "UNKNOWN_OP", "data": {"op": op}}
        with self.guard:
            pre_wave = int(self._meta_get("current_wave", "1"))
            status, code, data = fn(payload)
            if op != "health":
                audit_detail: dict[str, Any] = {"pre_wave": pre_wave}
                if op == "wave_data":
                    audit_detail["wave"] = int(data.get("wave") or payload.get("wave") or pre_wave)
                elif op == "attest":
                    audit_detail["lot_id"] = str(payload.get("lot_id") or "")
                    audit_detail["attempt"] = data.get("attempt")
                elif op == "adjust":
                    audit_detail["target_wave"] = payload.get("target_wave")
                    audit_detail["lot_id"] = payload.get("lot_id")
                    audit_detail["reason_code"] = payload.get("reason_code")
                elif op == "submit_wave":
                    audit_detail["wave"] = int(payload.get("wave") or pre_wave)
                elif op == "advance":
                    audit_detail["from_wave"] = pre_wave
                    audit_detail["archived_wave"] = data.get("archived_wave")
                self._record_audit(op, status, code, audit_detail)
            return {"status": status, "code": code, "data": data}


ENGINE: ClearingLedgerEngine | None = None


class UnixJSONHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        assert ENGINE is not None
        raw = self.rfile.readline(2 * 1024 * 1024)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("request must be JSON object")
        except Exception as exc:
            resp = {"status": 400, "code": "MALFORMED_JSON", "data": {"error": str(exc)}}
        else:
            resp = ENGINE.dispatch(req)
        out = (json.dumps(resp, sort_keys=True) + "\n").encode("utf-8")
        self.wfile.write(out)
        self.wfile.flush()


class ClearingUnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    global ENGINE
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    SOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()

    ENGINE = ClearingLedgerEngine(DB_PATH, LOG_DIR, GATE_DIR)
    srv = ClearingUnixServer(str(SOCK_PATH), UnixJSONHandler)
    os.chmod(SOCK_PATH, 0o666)

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        if SOCK_PATH.exists():
            SOCK_PATH.unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
