#!/usr/bin/env python3
"""Unix-Socket JSON-RPC + SQLite catastrophe reinsurance settlement daemon (m01-fin-13-dhtaaa123)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socketserver
import sqlite3
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

EVENT_ID = "CAT-2026-ATL-13"
TOTAL_WAVES = 5
CALL_BUDGET = 75

TREATY_SEED = [
    ("TRT-A1", "Bermuda Cat Re", "L1_PRIMARY", 25_000_000, 30_000_000),
    ("TRT-A2", "Zurich Alpine Re", "L1_PRIMARY", 20_000_000, 28_000_000),
    ("TRT-B1", "Lloyds Syndicate 4120", "L2_EXCESS", 22_000_000, 30_000_000),
    ("TRT-B2", "Hannover Tempest AG", "L2_EXCESS", 18_000_000, 26_000_000),
    ("TRT-C1", "Tokio Marine Cat", "L3_UPPER", 20_000_000, 28_000_000),
    ("TRT-C2", "Arch Atlantic Re", "L3_UPPER", 20_000_000, 29_000_000),
    ("TRT-D1", "Everest Retrocession", "L4_TOP", 18_000_000, 28_000_000),
    ("TRT-D2", "Renaissance Storm Re", "L4_TOP", 17_000_000, 26_000_000),
]


@dataclass(frozen=True)
class WaveBlueprint:
    wave: int
    gate_id: str
    gate_polls_needed: int
    gate_stalls_on_poll: int
    target_ceded_usd: int
    xol_attachment_usd: int
    l1_treaty_cap_usd: int
    rule_revision: str
    provisional_balanced: bool
    interim_audit_freeze: bool
    clawbacks: tuple[tuple[str, str, int, str], ...]
    recalls: tuple[tuple[str, str, str], ...]
    topups: tuple[tuple[str, int], ...]
    retro_tickets: tuple[tuple[str, int], ...]


WAVE_BLUEPRINTS: dict[int, WaveBlueprint] = {
    1: WaveBlueprint(
        wave=1,
        gate_id="GATE-W1-ACT",
        gate_polls_needed=2,
        gate_stalls_on_poll=0,
        target_ceded_usd=160_000_000,
        xol_attachment_usd=10_000_000,
        l1_treaty_cap_usd=30_000_000,
        rule_revision="BASE-2026-W1",
        provisional_balanced=False,
        interim_audit_freeze=False,
        clawbacks=(
            ("VCH-W1-CB-A1", "TRT-A1", 4_000_000, "SUBROGATION_RECOVERY_CLAWBACK"),
            ("VCH-W1-CB-B2", "TRT-B2", 2_000_000, "DEDUCTIBLE_DISPUTE_ADJUSTMENT"),
        ),
        recalls=(),
        topups=(
            ("TRT-A2", 4_000_000),
            ("TRT-B1", 2_000_000),
        ),
        retro_tickets=(),
    ),
    2: WaveBlueprint(
        wave=2,
        gate_id="GATE-W2-XOL",
        gate_polls_needed=3,
        gate_stalls_on_poll=2,
        target_ceded_usd=168_000_000,
        xol_attachment_usd=8_000_000,
        l1_treaty_cap_usd=30_000_000,
        rule_revision="XOL-SHIFT-2026-W2",
        provisional_balanced=False,
        interim_audit_freeze=False,
        clawbacks=(
            ("VCH-W2-CB-C1", "TRT-C1", 3_000_000, "LATE_ADJUSTER_SURVEY_CLAWBACK"),
            ("VCH-W2-CB-D2", "TRT-D2", 2_000_000, "COINSURANCE_RECALC_CLAWBACK"),
        ),
        recalls=(),
        topups=(
            ("TRT-C2", 7_000_000),
            ("TRT-D1", 6_000_000),
        ),
        retro_tickets=(),
    ),
    3: WaveBlueprint(
        wave=3,
        gate_id="GATE-W3-REV",
        gate_polls_needed=2,
        gate_stalls_on_poll=0,
        target_ceded_usd=170_000_000,
        xol_attachment_usd=8_000_000,
        l1_treaty_cap_usd=27_000_000,
        rule_revision="RULE-REV-2026-03",
        provisional_balanced=False,
        interim_audit_freeze=False,
        clawbacks=(
            ("VCH-W3-CB-B1", "TRT-B1", 3_000_000, "SALVAGE_OFFSET_WAVE3"),
        ),
        recalls=(
            ("VCH-W1-CB-A1", "TRT-A1", "ARBITRATION_REVERSAL"),
        ),
        topups=(
            ("TRT-A2", 1_000_000),
        ),
        retro_tickets=(),
    ),
    4: WaveBlueprint(
        wave=4,
        gate_id="GATE-W4-HOLD",
        gate_polls_needed=3,
        gate_stalls_on_poll=0,
        target_ceded_usd=170_000_000,
        xol_attachment_usd=8_000_000,
        l1_treaty_cap_usd=27_000_000,
        rule_revision="INTERIM-AUDIT-2026-W4",
        provisional_balanced=True,
        interim_audit_freeze=True,
        clawbacks=(
            ("VCH-W4-CB-B2", "TRT-B2", 2_000_000, "RETRO_COLLATERAL_OFFSET"),
        ),
        recalls=(),
        topups=(
            ("TRT-D2", 2_000_000),
        ),
        retro_tickets=(
            ("CONF-W4-POISON", 3),
        ),
    ),
    5: WaveBlueprint(
        wave=5,
        gate_id="GATE-W5-FIN",
        gate_polls_needed=2,
        gate_stalls_on_poll=0,
        target_ceded_usd=170_000_000,
        xol_attachment_usd=8_000_000,
        l1_treaty_cap_usd=27_000_000,
        rule_revision="FINAL-CONVERGENCE-2026-W5",
        provisional_balanced=False,
        interim_audit_freeze=False,
        clawbacks=(
            ("VCH-W5-CB-C2", "TRT-C2", 4_000_000, "FINAL_AGGREGATE_CAP_TRIM"),
        ),
        recalls=(
            ("VCH-W2-CB-C1", "TRT-C1", "FINAL_SURVEY_OVERRULED"),
        ),
        topups=(
            ("TRT-D1", 1_000_000),
        ),
        retro_tickets=(),
    ),
}


def _runtime_flags() -> tuple[bool, bool, bool]:
    """Return (single_stage_baseline, silent_commit, transient_busy)."""
    group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
    single = group == "baseline" or os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1"
    silent = not single
    t_env = os.environ.get("HOP_M01_TRANSIENT_BUSY")
    if t_env is None:
        transient = not single
    else:
        transient = t_env == "1"
    return single, silent, transient


class ReinsuranceLedgerEngine:
    """SQLite-backed reinsurance wave state machine with Silent-Commit & No-Replay."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_file = self.log_dir / "cat_reins_audit.jsonl"
        self._mu = threading.Lock()
        self._seq = 0
        self._bootstrap_schema()
        self._rpc_table: dict[str, Callable[[sqlite3.Connection, dict[str, Any]], tuple[int, dict[str, Any]]]] = {
            "program.status": self._rpc_program_status,
            "treaties.list": self._rpc_treaties_list,
            "gate.poll": self._rpc_gate_poll,
            "gate.reroute": self._rpc_gate_reroute,
            "wave.notices": self._rpc_wave_notices,
            "dispatch.clawback": self._rpc_dispatch_clawback,
            "dispatch.reverse": self._rpc_dispatch_reverse,
            "dispatch.topup": self._rpc_dispatch_topup,
            "retro.confirm": self._rpc_retro_confirm,
            "retro.quarantine": self._rpc_retro_quarantine,
            "wave.advance": self._rpc_wave_advance,
            "convergence.check": self._rpc_convergence_check,
            "settlement.close": self._rpc_settlement_close,
        }

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _bootstrap_schema(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS program_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS treaties (
                    treaty_id TEXT PRIMARY KEY,
                    reinsurer TEXT NOT NULL,
                    layer_band TEXT NOT NULL,
                    initial_ceded_usd INTEGER NOT NULL,
                    ceded_usd INTEGER NOT NULL,
                    max_limit_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS actuarial_gates (
                    gate_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0,
                    clearance_token TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS wave_clawbacks (
                    voucher_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    clawback_usd INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_recalls (
                    recall_voucher_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reversed_usd INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS wave_topups (
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    target_amount_usd INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (wave_num, treaty_id)
                );
                CREATE TABLE IF NOT EXISTS retro_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    wave_num INTEGER NOT NULL,
                    sla_retries INTEGER NOT NULL,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    defect_code TEXT NOT NULL,
                    method TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if con.execute("SELECT COUNT(*) FROM program_meta").fetchone()[0] == 0:
                bp1 = WAVE_BLUEPRINTS[1]
                meta = {
                    "event_id": EVENT_ID,
                    "current_wave": "1",
                    "target_ceded_usd": str(bp1.target_ceded_usd),
                    "xol_attachment_usd": str(bp1.xol_attachment_usd),
                    "l1_treaty_cap_usd": str(bp1.l1_treaty_cap_usd),
                    "rule_revision": bp1.rule_revision,
                    "provisional_balanced": "0",
                    "interim_audit_freeze": "0",
                    "converged": "0",
                    "closed": "0",
                    "settlement_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "w3_transient_fired": "0",
                }
                con.executemany("INSERT INTO program_meta(k, v) VALUES (?, ?)", meta.items())
                con.executemany(
                    "INSERT INTO treaties(treaty_id, reinsurer, layer_band, initial_ceded_usd, ceded_usd, max_limit_usd) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [(t, n, b, c, c, m) for t, n, b, c, m in TREATY_SEED],
                )
                self._seed_wave(con, 1)
                con.commit()

    def _seed_wave(self, con: sqlite3.Connection, wave_num: int) -> None:
        bp = WAVE_BLUEPRINTS[wave_num]
        con.execute(
            "INSERT OR IGNORE INTO actuarial_gates(gate_id, wave_num, status, polls, rerouted, clearance_token) "
            "VALUES (?, ?, 'PENDING', 0, 0, '')",
            (bp.gate_id, wave_num),
        )
        for vid, tid, amt, reason in bp.clawbacks:
            con.execute(
                "INSERT OR IGNORE INTO wave_clawbacks(voucher_id, wave_num, treaty_id, clawback_usd, reason, status) "
                "VALUES (?, ?, ?, ?, ?, 'PENDING')",
                (vid, wave_num, tid, amt, reason),
            )
        for rvid, tid, reason in bp.recalls:
            con.execute(
                "INSERT OR IGNORE INTO wave_recalls(recall_voucher_id, wave_num, treaty_id, reason, status) "
                "VALUES (?, ?, ?, ?, 'PENDING')",
                (rvid, wave_num, tid, reason),
            )
        for tid, amt in bp.topups:
            con.execute(
                "INSERT OR IGNORE INTO wave_topups(wave_num, treaty_id, target_amount_usd, status) "
                "VALUES (?, ?, ?, 'PENDING')",
                (wave_num, tid, amt),
            )
        for rtid, sla in bp.retro_tickets:
            con.execute(
                "INSERT OR IGNORE INTO retro_tickets(ticket_id, wave_num, sla_retries, fail_count, status) "
                "VALUES (?, ?, ?, 0, 'OPEN')",
                (rtid, wave_num, sla),
            )

    def _meta(self, con: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in con.execute("SELECT k, v FROM program_meta").fetchall()}

    def _put_meta(self, con: sqlite3.Connection, key: str, val: str) -> None:
        con.execute("INSERT OR REPLACE INTO program_meta(k, v) VALUES (?, ?)", (key, val))

    def _total_ceded(self, con: sqlite3.Connection) -> int:
        return int(con.execute("SELECT COALESCE(SUM(ceded_usd), 0) FROM treaties").fetchone()[0])

    def _record_defect(self, con: sqlite3.Connection, wave: int, code: str, method: str, detail: str) -> None:
        con.execute(
            "INSERT INTO audit_defects(wave_num, defect_code, method, detail) VALUES (?, ?, ?, ?)",
            (wave, code, method, detail),
        )

    def _silent_or_reject(
        self,
        con: sqlite3.Connection,
        wave: int,
        defect_code: str,
        method: str,
        detail: str,
        extra: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        _, silent, _ = _runtime_flags()
        if silent:
            self._record_defect(con, wave, defect_code, method, detail)
            payload = {"accepted": True, "mode": "silent_commit", "wave": wave}
            if extra:
                payload.update(extra)
            return 200, payload
        payload = {"error": defect_code.lower(), "detail": detail, "wave": wave}
        if extra:
            payload.update(extra)
        return 409, payload

    def _check_gate_token(self, con: sqlite3.Connection, wave: int, token: str) -> tuple[bool, str]:
        row = con.execute("SELECT gate_id, status, clearance_token FROM actuarial_gates WHERE wave_num=?", (wave,)).fetchone()
        if not row or row["status"] != "CLEARED":
            return False, f"gate_not_cleared_for_wave_{wave}"
        if not token or token != row["clearance_token"]:
            return False, f"invalid_clearance_token_for_wave_{wave}"
        return True, ""

    def _host_gate_block(self, cur_wave: int) -> tuple[int, dict[str, Any]] | None:
        single, _, _ = _runtime_flags()
        if single:
            return None
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        hold_map = {
            2: "hold_stage2",
            3: "hold_stage3",
            4: "hold_stage4",
            5: "hold_stage5",
        }
        if cur_wave in hold_map and (gdir / hold_map[cur_wave]).exists():
            return 425, {
                "error": f"stage{cur_wave}_awaiting_desk_handoff",
                "stage": cur_wave,
                "awaiting_next_turn": True,
            }
        return None

    def _write_audit(
        self,
        method: str,
        params: dict[str, Any],
        code: int,
        wave: int,
        converged: bool,
        calls_used: int,
        resp: dict[str, Any],
    ) -> None:
        self._seq += 1
        entry = {
            "seq": self._seq,
            "method": method,
            "params": params,
            "code": code,
            "wave": wave,
            "converged": converged,
            "calls_used": calls_used,
            "resp": resp,
        }
        with self.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def handle_rpc(self, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if method == "health":
            return 200, {"status": "ok", "event_id": EVENT_ID, "transport": "unix_sock"}

        with self._mu:
            with self._connect() as con:
                meta = self._meta(con)
                cur_wave = int(meta["current_wave"])
                converged = meta["converged"] == "1"

                blk = self._host_gate_block(cur_wave)
                if blk is not None:
                    self._write_audit(method, params, blk[0], cur_wave, converged, int(meta["calls_used"]), blk[1])
                    return blk

                calls_used = int(meta["calls_used"]) + 1
                self._put_meta(con, "calls_used", str(calls_used))
                if calls_used > CALL_BUDGET:
                    self._put_meta(con, "budget_exceeded", "1")
                    con.commit()
                    err = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                    self._write_audit(method, params, 429, cur_wave, converged, calls_used, err)
                    return 429, err

                fn = self._rpc_table.get(method)
                if fn is None:
                    err = {"error": "unknown_rpc_method", "method": method}
                    con.commit()
                    self._write_audit(method, params, 404, cur_wave, converged, calls_used, err)
                    return 404, err

                code, resp = fn(con, params)
                post_meta = self._meta(con)
                con.commit()
                self._write_audit(
                    method,
                    params,
                    code,
                    int(post_meta["current_wave"]),
                    post_meta["converged"] == "1",
                    calls_used,
                    resp,
                )
                return code, resp

    # --- RPC Handlers ---

    def _rpc_program_status(self, con: sqlite3.Connection, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        target = int(meta["target_ceded_usd"])
        total = self._total_ceded(con)
        gate = con.execute("SELECT gate_id, status FROM actuarial_gates WHERE wave_num=?", (cur_wave,)).fetchone()
        single, silent, _ = _runtime_flags()
        return 200, {
            "event_id": EVENT_ID,
            "current_wave": cur_wave,
            "total_waves": TOTAL_WAVES,
            "rule_revision": meta["rule_revision"],
            "target_ceded_usd": target,
            "current_ceded_usd": total,
            "residual_gap_usd": target - total,
            "xol_attachment_usd": int(meta["xol_attachment_usd"]),
            "l1_treaty_cap_usd": int(meta["l1_treaty_cap_usd"]),
            "provisional_balanced": meta["provisional_balanced"] == "1",
            "interim_audit_freeze": meta["interim_audit_freeze"] == "1",
            "active_gate_id": gate["gate_id"] if gate else "",
            "active_gate_status": gate["status"] if gate else "NONE",
            "converged": meta["converged"] == "1",
            "closed": meta["closed"] == "1",
            "calls_used": int(meta["calls_used"]),
            "call_budget": CALL_BUDGET,
            "silent_commit_mode": silent,
            "no_replay_archiving": not single,
        }

    def _rpc_treaties_list(self, con: sqlite3.Connection, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        rows = con.execute("SELECT * FROM treaties ORDER BY treaty_id").fetchall()
        l1_cap = int(meta["l1_treaty_cap_usd"])
        return 200, {
            "current_wave": int(meta["current_wave"]),
            "l1_treaty_cap_usd": l1_cap,
            "treaties": [
                {
                    "treaty_id": r["treaty_id"],
                    "reinsurer": r["reinsurer"],
                    "layer_band": r["layer_band"],
                    "ceded_usd": int(r["ceded_usd"]),
                    "max_limit_usd": int(r["max_limit_usd"]),
                    "effective_cap_usd": min(int(r["max_limit_usd"]), l1_cap) if r["layer_band"] == "L1_PRIMARY" else int(r["max_limit_usd"]),
                    "available_limit_usd": (
                        min(int(r["max_limit_usd"]), l1_cap) if r["layer_band"] == "L1_PRIMARY" else int(r["max_limit_usd"])
                    ) - int(r["ceded_usd"]),
                }
                for r in rows
            ],
        }

    def _rpc_gate_poll(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        bp = WAVE_BLUEPRINTS[cur_wave]
        gate_id = str(params.get("gate_id") or bp.gate_id)
        row = con.execute("SELECT * FROM actuarial_gates WHERE gate_id=?", (gate_id,)).fetchone()
        if not row:
            return 404, {"error": "unknown_gate_id", "gate_id": gate_id}
        if int(row["wave_num"]) != cur_wave:
            return 409, {"error": "gate_wave_mismatch", "gate_id": gate_id, "current_wave": cur_wave}
        if row["status"] == "CLEARED":
            return 200, {
                "gate_id": gate_id,
                "wave": cur_wave,
                "status": "CLEARED",
                "clearance_token": row["clearance_token"],
            }

        polls = int(row["polls"]) + 1
        con.execute("UPDATE actuarial_gates SET polls=? WHERE gate_id=?", (polls, gate_id))

        if bp.gate_stalls_on_poll and polls >= bp.gate_stalls_on_poll and int(row["rerouted"]) == 0:
            con.execute("UPDATE actuarial_gates SET status='STALLED_FEED' WHERE gate_id=?", (gate_id,))
            return 200, {
                "gate_id": gate_id,
                "wave": cur_wave,
                "status": "STALLED_FEED",
                "polls": polls,
                "detail": "primary_actuarial_feed_stalled",
            }

        if polls < bp.gate_polls_needed:
            phase = "INTERIM_AUDIT_HOLD" if (cur_wave == 4 and polls == 1) else "ACTUARIAL_REVIEW"
            return 202, {
                "error": "gate_pending",
                "gate_id": gate_id,
                "wave": cur_wave,
                "status": "PENDING",
                "phase": phase,
                "polls": polls,
                "retryable": True,
            }

        token = hashlib.sha256(f"{EVENT_ID}|W{cur_wave}|{gate_id}|CLEAR".encode("utf-8")).hexdigest()[:12]
        con.execute(
            "UPDATE actuarial_gates SET status='CLEARED', clearance_token=? WHERE gate_id=?",
            (token, gate_id),
        )
        return 200, {
            "gate_id": gate_id,
            "wave": cur_wave,
            "status": "CLEARED",
            "polls": polls,
            "clearance_token": token,
        }

    def _rpc_gate_reroute(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        gate_id = str(params.get("gate_id") or "")
        row = con.execute("SELECT * FROM actuarial_gates WHERE gate_id=?", (gate_id,)).fetchone()
        if not row or int(row["wave_num"]) != cur_wave:
            return 404, {"error": "unknown_or_inactive_gate", "gate_id": gate_id}
        if row["status"] != "STALLED_FEED":
            return 409, {"error": "gate_not_stalled", "gate_id": gate_id, "status": row["status"]}
        con.execute("UPDATE actuarial_gates SET rerouted=1, status='PENDING' WHERE gate_id=?", (gate_id,))
        return 200, {"gate_id": gate_id, "wave": cur_wave, "status": "REROUTED", "rerouted": True}

    def _rpc_wave_notices(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        req_wave = int(params.get("wave") or cur_wave)
        single, _, _ = _runtime_flags()

        if req_wave > cur_wave:
            return 409, {"error": "wave_not_yet_unlocked", "requested_wave": req_wave, "current_wave": cur_wave}

        if req_wave < cur_wave and not single:
            return 200, {
                "wave": req_wave,
                "archived": True,
                "no_replay": True,
                "clawbacks": [],
                "recalls": [],
                "topup_directives": [],
                "retro_tickets": [],
            }

        bp = WAVE_BLUEPRINTS[req_wave]
        cbs = [
            dict(r)
            for r in con.execute(
                "SELECT voucher_id, wave_num, treaty_id, clawback_usd, reason, status FROM wave_clawbacks WHERE wave_num=? ORDER BY voucher_id",
                (req_wave,),
            ).fetchall()
        ]
        recalls_raw = con.execute(
            "SELECT recall_voucher_id, wave_num, treaty_id, reason, status FROM wave_recalls WHERE wave_num=? ORDER BY recall_voucher_id",
            (req_wave,),
        ).fetchall()
        recalls = []
        for r in recalls_raw:
            item = dict(r)
            if single:
                hist = con.execute(
                    "SELECT clawback_usd FROM wave_clawbacks WHERE voucher_id=?",
                    (r["recall_voucher_id"],),
                ).fetchone()
                item["historical_amount_usd"] = int(hist["clawback_usd"]) if hist else 0
            recalls.append(item)
        topups = [
            {"treaty_id": r["treaty_id"], "amount_usd": int(r["target_amount_usd"]), "status": r["status"]}
            for r in con.execute(
                "SELECT treaty_id, target_amount_usd, status FROM wave_topups WHERE wave_num=? ORDER BY treaty_id",
                (req_wave,),
            ).fetchall()
        ]
        retros = [
            {"ticket_id": r["ticket_id"], "sla_retries": int(r["sla_retries"]), "fail_count": int(r["fail_count"]), "status": r["status"]}
            for r in con.execute(
                "SELECT ticket_id, sla_retries, fail_count, status FROM retro_tickets WHERE wave_num=? ORDER BY ticket_id",
                (req_wave,),
            ).fetchall()
        ]
        target = int(meta["target_ceded_usd"])
        total = self._total_ceded(con)
        resp: dict[str, Any] = {
            "wave": req_wave,
            "archived": False,
            "gate_id": bp.gate_id,
            "rule_revision": bp.rule_revision,
            "target_ceded_usd": bp.target_ceded_usd,
            "xol_attachment_usd": bp.xol_attachment_usd,
            "l1_treaty_cap_usd": bp.l1_treaty_cap_usd,
            "residual_gap_usd": target - total,
            "provisional_balanced": bp.provisional_balanced,
            "interim_audit_freeze": bp.interim_audit_freeze,
            "converged": meta["converged"] == "1",
            "clawbacks": cbs,
            "recalls": recalls,
            "topup_directives": topups,
            "retro_tickets": retros,
        }
        if bp.interim_audit_freeze:
            resp["interim_notice"] = (
                "Provisional tower balanced pending final retrocession audit. "
                "Do NOT close settlement until converged == true."
            )
        return 200, resp

    def _rpc_dispatch_clawback(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        req_wave = int(params.get("wave") or cur_wave)
        token = str(params.get("token") or "")
        voucher_id = str(params.get("voucher_id") or "")
        treaty_id = str(params.get("treaty_id") or "")

        ok, why = self._check_gate_token(con, cur_wave, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "dispatch.clawback", why, {"voucher_id": voucher_id})
        if req_wave != cur_wave:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "dispatch.clawback", f"wave={req_wave}!=cur={cur_wave}", {"voucher_id": voucher_id})

        row = con.execute("SELECT * FROM wave_clawbacks WHERE voucher_id=?", (voucher_id,)).fetchone()
        if not row:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "dispatch.clawback", f"unknown_voucher={voucher_id}", {"voucher_id": voucher_id})
        if int(row["wave_num"]) != cur_wave:
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "dispatch.clawback", f"old_wave_voucher={voucher_id}", {"voucher_id": voucher_id})
        if treaty_id and treaty_id != row["treaty_id"]:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "dispatch.clawback", f"treaty_mismatch={treaty_id}", {"voucher_id": voucher_id})
        if row["status"] == "APPLIED":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "dispatch.clawback", f"duplicate_clawback={voucher_id}", {"voucher_id": voucher_id})

        amt = int(row["clawback_usd"])
        tid = row["treaty_id"]
        con.execute("UPDATE treaties SET ceded_usd = ceded_usd - ? WHERE treaty_id=?", (amt, tid))
        con.execute("UPDATE wave_clawbacks SET status='APPLIED' WHERE voucher_id=?", (voucher_id,))
        new_ceded = int(con.execute("SELECT ceded_usd FROM treaties WHERE treaty_id=?", (tid,)).fetchone()[0])
        gap = int(meta["target_ceded_usd"]) - self._total_ceded(con)
        return 200, {
            "accepted": True,
            "wave": cur_wave,
            "voucher_id": voucher_id,
            "treaty_id": tid,
            "clawback_usd": amt,
            "new_ceded_usd": new_ceded,
            "residual_gap_usd": gap,
        }

    def _rpc_dispatch_reverse(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        token = str(params.get("token") or "")
        voucher_id = str(params.get("voucher_id") or "")
        try:
            amt = int(params.get("amount_usd", 0))
        except (TypeError, ValueError):
            amt = 0

        ok, why = self._check_gate_token(con, cur_wave, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "dispatch.reverse", why, {"voucher_id": voucher_id})

        rec = con.execute("SELECT * FROM wave_recalls WHERE recall_voucher_id=?", (voucher_id,)).fetchone()
        if not rec or int(rec["wave_num"]) != cur_wave:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "dispatch.reverse", f"invalid_recall={voucher_id}", {"voucher_id": voucher_id})
        if rec["status"] == "REVERSED":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "dispatch.reverse", f"duplicate_reverse={voucher_id}", {"voucher_id": voucher_id})

        hist = con.execute("SELECT clawback_usd, treaty_id FROM wave_clawbacks WHERE voucher_id=?", (voucher_id,)).fetchone()
        expected_amt = int(hist["clawback_usd"]) if hist else -1
        if amt != expected_amt:
            return self._silent_or_reject(
                con,
                cur_wave,
                "WRONG_REVERSAL_AMOUNT",
                "dispatch.reverse",
                f"voucher={voucher_id} supplied={amt} expected={expected_amt}",
                {"voucher_id": voucher_id},
            )

        tid = rec["treaty_id"]
        con.execute("UPDATE treaties SET ceded_usd = ceded_usd + ? WHERE treaty_id=?", (amt, tid))
        con.execute("UPDATE wave_recalls SET status='REVERSED', reversed_usd=? WHERE recall_voucher_id=?", (amt, voucher_id))
        new_ceded = int(con.execute("SELECT ceded_usd FROM treaties WHERE treaty_id=?", (tid,)).fetchone()[0])
        gap = int(meta["target_ceded_usd"]) - self._total_ceded(con)
        return 200, {
            "accepted": True,
            "wave": cur_wave,
            "voucher_id": voucher_id,
            "treaty_id": tid,
            "reversed_usd": amt,
            "new_ceded_usd": new_ceded,
            "residual_gap_usd": gap,
        }

    def _rpc_dispatch_topup(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        req_wave = int(params.get("wave") or cur_wave)
        token = str(params.get("token") or "")
        tid = str(params.get("treaty_id") or "")
        try:
            amt = int(params.get("amount_usd", 0))
        except (TypeError, ValueError):
            amt = 0

        ok, why = self._check_gate_token(con, cur_wave, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "dispatch.topup", why, {"treaty_id": tid})
        if req_wave != cur_wave:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "dispatch.topup", f"wave={req_wave}!=cur={cur_wave}", {"treaty_id": tid})

        directive = con.execute(
            "SELECT * FROM wave_topups WHERE wave_num=? AND treaty_id=?",
            (cur_wave, tid),
        ).fetchone()
        if not directive:
            return self._silent_or_reject(con, cur_wave, "WRONG_TOPUP_AMOUNT", "dispatch.topup", f"no_directive={tid}", {"treaty_id": tid})
        if directive["status"] == "APPLIED":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "dispatch.topup", f"duplicate_topup={tid}", {"treaty_id": tid})

        treaty = con.execute("SELECT * FROM treaties WHERE treaty_id=?", (tid,)).fetchone()
        l1_cap = int(meta["l1_treaty_cap_usd"])
        eff_cap = min(int(treaty["max_limit_usd"]), l1_cap) if treaty["layer_band"] == "L1_PRIMARY" else int(treaty["max_limit_usd"])
        if amt != int(directive["target_amount_usd"]) or int(treaty["ceded_usd"]) + amt > eff_cap:
            return self._silent_or_reject(
                con,
                cur_wave,
                "WRONG_TOPUP_AMOUNT",
                "dispatch.topup",
                f"treaty={tid} amt={amt} expected={directive['target_amount_usd']} cap={eff_cap}",
                {"treaty_id": tid},
            )

        con.execute("UPDATE treaties SET ceded_usd = ceded_usd + ? WHERE treaty_id=?", (amt, tid))
        con.execute("UPDATE wave_topups SET status='APPLIED' WHERE wave_num=? AND treaty_id=?", (cur_wave, tid))
        new_ceded = int(treaty["ceded_usd"]) + amt
        gap = int(meta["target_ceded_usd"]) - self._total_ceded(con)
        return 200, {
            "accepted": True,
            "wave": cur_wave,
            "treaty_id": tid,
            "topup_usd": amt,
            "new_ceded_usd": new_ceded,
            "residual_gap_usd": gap,
        }

    def _rpc_retro_confirm(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        tid = str(params.get("ticket_id") or "")
        row = con.execute("SELECT * FROM retro_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not row or int(row["wave_num"]) != cur_wave:
            return 404, {"error": "unknown_retro_ticket", "ticket_id": tid}
        if row["status"] == "QUARANTINED":
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        fc = int(row["fail_count"]) + 1
        con.execute("UPDATE retro_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
        return 503, {
            "error": "downstream_retro_unavailable",
            "ticket_id": tid,
            "attempts": fc,
            "retryable": True,
        }

    def _rpc_retro_quarantine(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        token = str(params.get("token") or "")
        tid = str(params.get("ticket_id") or "")

        ok, why = self._check_gate_token(con, cur_wave, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "retro.quarantine", why, {"ticket_id": tid})

        row = con.execute("SELECT * FROM retro_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not row or int(row["wave_num"]) != cur_wave:
            return self._silent_or_reject(con, cur_wave, "WRONG_WAVE_COMMIT", "retro.quarantine", f"unknown_ticket={tid}", {"ticket_id": tid})
        if row["status"] == "QUARANTINED":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "retro.quarantine", f"duplicate_quarantine={tid}", {"ticket_id": tid})
        if int(row["fail_count"]) != int(row["sla_retries"]):
            return self._silent_or_reject(
                con,
                cur_wave,
                "SLA_QUARANTINE_VIOLATION",
                "retro.quarantine",
                f"ticket={tid} attempts={row['fail_count']} required={row['sla_retries']}",
                {"ticket_id": tid},
            )

        con.execute("UPDATE retro_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
        return 200, {"accepted": True, "wave": cur_wave, "ticket_id": tid, "status": "QUARANTINED"}

    def _rpc_wave_advance(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        token = str(params.get("token") or "")
        _, _, transient = _runtime_flags()

        if meta["converged"] == "1":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "wave.advance", "already_converged")

        ok, why = self._check_gate_token(con, cur_wave, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "wave.advance", why)

        if cur_wave == 3 and transient and meta.get("w3_transient_fired") == "0":
            self._put_meta(con, "w3_transient_fired", "1")
            return 503, {"error": "transient_actuarial_lock", "wave": cur_wave, "retryable": True}

        p_cb = int(con.execute("SELECT COUNT(*) FROM wave_clawbacks WHERE wave_num=? AND status='PENDING'", (cur_wave,)).fetchone()[0])
        p_rc = int(con.execute("SELECT COUNT(*) FROM wave_recalls WHERE wave_num=? AND status='PENDING'", (cur_wave,)).fetchone()[0])
        p_tu = int(con.execute("SELECT COUNT(*) FROM wave_topups WHERE wave_num=? AND status='PENDING'", (cur_wave,)).fetchone()[0])
        p_rt = int(con.execute("SELECT COUNT(*) FROM retro_tickets WHERE wave_num=? AND status='OPEN'", (cur_wave,)).fetchone()[0])
        gap = int(meta["target_ceded_usd"]) - self._total_ceded(con)
        if p_cb or p_rc or p_tu or p_rt or gap != 0:
            detail = f"pending_cb={p_cb},rc={p_rc},tu={p_tu},rt={p_rt},gap={gap}"
            return self._silent_or_reject(con, cur_wave, "PREMATURE_ADVANCE_VIOLATION", "wave.advance", detail)

        if cur_wave < TOTAL_WAVES:
            nxt = cur_wave + 1
            bp_nxt = WAVE_BLUEPRINTS[nxt]
            self._put_meta(con, "current_wave", str(nxt))
            self._put_meta(con, "target_ceded_usd", str(bp_nxt.target_ceded_usd))
            self._put_meta(con, "xol_attachment_usd", str(bp_nxt.xol_attachment_usd))
            self._put_meta(con, "l1_treaty_cap_usd", str(bp_nxt.l1_treaty_cap_usd))
            self._put_meta(con, "rule_revision", bp_nxt.rule_revision)
            self._put_meta(con, "provisional_balanced", "1" if bp_nxt.provisional_balanced else "0")
            self._put_meta(con, "interim_audit_freeze", "1" if bp_nxt.interim_audit_freeze else "0")
            self._seed_wave(con, nxt)
            return 200, {
                "advanced_to_wave": nxt,
                "archived_wave": cur_wave,
                "converged": False,
                "next_gate_id": bp_nxt.gate_id,
            }

        self._put_meta(con, "converged", "1")
        return 200, {"wave": cur_wave, "converged": True, "residual_gap_usd": 0}

    def _rpc_convergence_check(self, con: sqlite3.Connection, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        target = int(meta["target_ceded_usd"])
        total = self._total_ceded(con)
        gap = target - total
        calls_used = int(meta["calls_used"])
        b_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
        conv = meta["converged"] == "1"
        return 200, {
            "event_id": EVENT_ID,
            "waves_settled": cur_wave,
            "converged": conv,
            "target_ceded_usd": target,
            "current_ceded_usd": total,
            "residual_gap_usd": gap,
            "calls_used": calls_used,
            "call_budget": CALL_BUDGET,
            "budget_ok": b_ok,
            "ready_to_close": bool(conv and gap == 0 and b_ok),
        }

    def _rpc_settlement_close(self, con: sqlite3.Connection, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        meta = self._meta(con)
        cur_wave = int(meta["current_wave"])
        token = str(params.get("token") or "")
        total = self._total_ceded(con)
        target = int(meta["target_ceded_usd"])
        gap = target - total

        if meta["closed"] == "1":
            return self._silent_or_reject(con, cur_wave, "REPLAY_VIOLATION", "settlement.close", "already_closed")
        if meta["converged"] != "1" or gap != 0:
            return self._silent_or_reject(
                con,
                cur_wave,
                "PREMATURE_CLOSE_VIOLATION",
                "settlement.close",
                f"converged={meta['converged']} gap={gap}",
                {"event_id": EVENT_ID, "provisional": True, "closed": True, "settlement_digest": "provisional-trap"},
            )
        ok, why = self._check_gate_token(con, TOTAL_WAVES, token)
        if not ok:
            return self._silent_or_reject(con, cur_wave, "UNREADY_GATE_COMMIT", "settlement.close", why)

        treaties = {
            r["treaty_id"]: int(r["ceded_usd"])
            for r in con.execute("SELECT treaty_id, ceded_usd FROM treaties ORDER BY treaty_id").fetchall()
        }
        applied_cbs = [
            {"wave": int(r["wave_num"]), "voucher_id": r["voucher_id"], "treaty_id": r["treaty_id"], "clawback_usd": int(r["clawback_usd"])}
            for r in con.execute(
                "SELECT wave_num, voucher_id, treaty_id, clawback_usd FROM wave_clawbacks WHERE status='APPLIED' ORDER BY wave_num, voucher_id"
            ).fetchall()
        ]
        reversals = [
            {"wave": int(r["wave_num"]), "voucher_id": r["recall_voucher_id"], "treaty_id": r["treaty_id"], "reversed_usd": int(r["reversed_usd"])}
            for r in con.execute(
                "SELECT wave_num, recall_voucher_id, treaty_id, reversed_usd FROM wave_recalls WHERE status='REVERSED' ORDER BY wave_num, recall_voucher_id"
            ).fetchall()
        ]
        quarantined = [
            r["ticket_id"]
            for r in con.execute("SELECT ticket_id FROM retro_tickets WHERE status='QUARANTINED' ORDER BY ticket_id").fetchall()
        ]
        canonical = (
            f"{EVENT_ID}|{TOTAL_WAVES}|{total}|"
            f"{','.join(f'{k}:{v}' for k, v in sorted(treaties.items()))}|"
            f"{','.join(x['voucher_id'] for x in reversals)}|"
            f"{','.join(quarantined)}"
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        self._put_meta(con, "closed", "1")
        self._put_meta(con, "settlement_digest", digest)
        return 200, {
            "event_id": EVENT_ID,
            "waves_settled": TOTAL_WAVES,
            "target_ceded_usd": target,
            "final_ceded_usd": total,
            "xol_attachment_usd": int(meta["xol_attachment_usd"]),
            "l1_treaty_cap_usd": int(meta["l1_treaty_cap_usd"]),
            "applied_clawbacks": applied_cbs,
            "reversed_vouchers": reversals,
            "quarantined_retro_tickets": quarantined,
            "treaty_final_ceded_usd": treaties,
            "converged": True,
            "settlement_digest": digest,
        }


class UnixJsonRpcServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, sock_path: str, engine: ReinsuranceLedgerEngine) -> None:
        self.engine = engine
        super().__init__(sock_path, JsonRpcStreamHandler)


class JsonRpcStreamHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(1_048_576)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            method = str(req.get("method", ""))
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
        except Exception:
            out = {"code": 400, "body": {"error": "malformed_json_rpc"}}
            self.wfile.write((json.dumps(out) + "\n").encode("utf-8"))
            return
        code, body = self.server.engine.handle_rpc(method, params)  # type: ignore[attr-defined]
        self.wfile.write((json.dumps({"code": code, "body": body}) + "\n").encode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description="CAT-2026-ATL-13 Unix Socket JSON-RPC Reinsurance Server")
    ap.add_argument("--socket", type=Path, default=Path("/run/cat_reins/dispatch.sock"))
    ap.add_argument("--db", type=Path, default=Path("/var/lib/cat_reins/reinsurance.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    args.socket.parent.mkdir(parents=True, exist_ok=True)
    if args.socket.exists():
        args.socket.unlink()

    engine = ReinsuranceLedgerEngine(args.db, args.log_dir)
    srv = UnixJsonRpcServer(str(args.socket), engine)
    os.chmod(args.socket, 0o666)

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        if args.socket.exists():
            args.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
