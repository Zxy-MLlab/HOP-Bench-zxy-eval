#!/usr/bin/env python3
"""Unix-socket + SQLite daemon for m01-med-07-fyzev (Municipal Cold-Chain Dispatch)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socketserver
import sqlite3
import threading
import time
from pathlib import Path

CAMPAIGN_ID = "VAX-MUN-2026-Q4"
TOTAL_ROUNDS = 5
CALL_BUDGET = 96

PRIORITY_RANK = {"CRITICAL": 3, "URGENT": 2, "ROUTINE": 1}
RETRY_CEILING = {"CLASS_A": 3, "CLASS_B": 2}

SEED_CLINICS = [
    ("CLN-01", "Eastside Pediatric Hub", 300, 300, 0, "ROUTINE", 30),
    ("CLN-02", "Downtown Family Clinic", 260, 260, 0, "ROUTINE", 30),
    ("CLN-03", "Northgate Immunization", 240, 240, 0, "ROUTINE", 30),
    ("CLN-04", "Riverbend Child Health", 220, 220, 0, "ROUTINE", 30),
    ("CLN-05", "Southpark Community", 200, 200, 0, "ROUTINE", 30),
    ("CLN-06", "Bayview Public Health", 180, 180, 0, "ROUTINE", 30),
]

SEED_EXCURSIONS = [
    ("EXC-R1-01", 1, "CLN-03", "LOT-OLD-301", "FREEZER_8C_BREACH", 60),
    ("EXC-R2-01", 2, "CLN-02", "LOT-OLD-202", "COMPRESSOR_FAULT", 80),
    ("EXC-R2-02", 2, "CLN-05", "LOT-OLD-502", "DOOR_AJAR_ALARM", 50),
    ("EXC-R3-01", 3, "CLN-01", "LOT-OLD-103", "GLYCOL_DRIFT", 40),
    ("EXC-R4-01", 4, "CLN-06", "LOT-OLD-604", "POWER_TRANSFER_SPIKE", 50),
]

SEED_DIRECTIVES = [
    ("DIR-R3-01", 3, "CLN-04", "CRITICAL", 60, 260, "Pediatric outbreak surge: elevate CLN-04 to CRITICAL, min shelf-life 60d, target 260 doses"),
    ("DIR-R3-02", 3, "CLN-01", "URGENT", 30, 300, "Regional clinic priority update: elevate CLN-01 to URGENT"),
]

SEED_RECALLS = [
    ("REC-R3-01", 3, 1, "DSP-R1-01", "CLN-03", "LOT-N101", "DEP-NORTH", 60, "Post-distribution cryo seal advisory on Round 1 dispatch"),
    ("REC-R5-01", 5, 2, "DSP-R2-02", "CLN-05", "LOT-C201", "DEP-CENTRAL", 50, "Late courier thermal logger excursion on Round 2 dispatch"),
]

# (gate_id, round_num, depot_id, lot_code, available_doses, shelf_life_days, sensor_tier, probe_mode)
SEED_QA_GATES = [
    ("QA-R1-01", 1, "DEP-NORTH", "LOT-N101", 100, 45, "CLASS_A", "STALL_REROUTE"),
    ("QA-R2-ERR", 2, "DEP-SOUTH", "LOT-S299", 100, 60, "CLASS_B", "POISON_503"),
    ("QA-R2-01", 2, "DEP-CENTRAL", "LOT-C201", 150, 50, "CLASS_A", "NORMAL_2STEP"),
    ("QA-R3-SHORT", 3, "DEP-NORTH", "LOT-N301", 120, 40, "CLASS_B", "NORMAL_2STEP"),
    ("QA-R3-LONG", 3, "DEP-SOUTH", "LOT-S302", 80, 90, "CLASS_A", "STALL_REROUTE"),
    ("QA-R4-ERR", 4, "DEP-NORTH", "LOT-N499", 80, 75, "CLASS_A", "POISON_503"),
    ("QA-R4-01", 4, "DEP-CENTRAL", "LOT-C401", 90, 75, "CLASS_A", "NORMAL_2STEP"),
    ("QA-R5-01", 5, "DEP-SOUTH", "LOT-S501", 100, 90, "CLASS_A", "STALL_REROUTE"),
]


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


class ColdChainEngine:
    """SQLite-backed state machine for 5-round cold-chain dispatch."""

    def __init__(self, db_path: Path, log_dir: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.gate_dir = gate_dir
        self.audit_log = log_dir / "coldchain_audit.jsonl"
        self._lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)

        self.single_stage = _env_flag("HOP_M01_SINGLE_STAGE", False)
        self.transient_busy_enabled = _env_flag("HOP_M01_TRANSIENT_BUSY", not self.single_stage)
        self.silent_commit = _env_flag("HOP_M01_SILENT_COMMIT", not self.single_stage)
        self.no_replay = _env_flag("HOP_M01_NO_REPLAY", not self.single_stage)
        self._bootstrap_db()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap_db(self) -> None:
        with self._open() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS campaign_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clinics (
                    clinic_id TEXT PRIMARY KEY,
                    district TEXT NOT NULL,
                    target_doses INTEGER NOT NULL,
                    usable_doses INTEGER NOT NULL,
                    recalled_doses INTEGER NOT NULL,
                    priority_tier TEXT NOT NULL,
                    min_shelf_life_days INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS excursions (
                    excursion_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    clinic_id TEXT NOT NULL,
                    lot_code TEXT NOT NULL,
                    cause TEXT NOT NULL,
                    spoiled_doses INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'REPORTED'
                );
                CREATE TABLE IF NOT EXISTS directives (
                    directive_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    clinic_id TEXT NOT NULL,
                    new_priority TEXT NOT NULL,
                    new_min_shelf_life INTEGER NOT NULL,
                    new_target_doses INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    applied INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recalls (
                    recall_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    orig_round INTEGER NOT NULL,
                    orig_dispatch_id TEXT NOT NULL,
                    clinic_id TEXT NOT NULL,
                    expected_lot TEXT NOT NULL,
                    expected_depot TEXT NOT NULL,
                    expected_doses INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS qa_gates (
                    gate_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    depot_id TEXT NOT NULL,
                    lot_code TEXT NOT NULL,
                    available_doses INTEGER NOT NULL,
                    shelf_life_days INTEGER NOT NULL,
                    sensor_tier TEXT NOT NULL,
                    probe_mode TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'QUEUED',
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_attempts INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS dispatches (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dispatch_id TEXT NOT NULL,
                    round_num INTEGER NOT NULL,
                    clinic_id TEXT NOT NULL,
                    gate_id TEXT NOT NULL,
                    depot_id TEXT NOT NULL,
                    lot_code TEXT NOT NULL,
                    doses INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_violations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    seq INTEGER NOT NULL,
                    round_num INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if conn.execute("SELECT COUNT(*) FROM campaign_state").fetchone()[0] == 0:
                init_kv = {
                    "campaign_id": CAMPAIGN_ID,
                    "current_round": "1",
                    "total_rounds": str(TOTAL_ROUNDS),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "sealed": "0",
                    "coldchain_digest": "",
                    "seq": "0",
                    "transient_r2_fired": "0",
                    "transient_r5_fired": "0",
                }
                conn.executemany("INSERT INTO campaign_state(k, v) VALUES (?, ?)", list(init_kv.items()))
                conn.executemany(
                    "INSERT INTO clinics(clinic_id, district, target_doses, usable_doses, recalled_doses, priority_tier, min_shelf_life_days) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    SEED_CLINICS,
                )
                conn.executemany(
                    "INSERT INTO excursions(excursion_id, round_num, clinic_id, lot_code, cause, spoiled_doses) VALUES (?, ?, ?, ?, ?, ?)",
                    SEED_EXCURSIONS,
                )
                conn.executemany(
                    "INSERT INTO directives(directive_id, round_num, clinic_id, new_priority, new_min_shelf_life, new_target_doses, summary) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    SEED_DIRECTIVES,
                )
                conn.executemany(
                    "INSERT INTO recalls(recall_id, round_num, orig_round, orig_dispatch_id, clinic_id, expected_lot, expected_depot, expected_doses, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    SEED_RECALLS,
                )
                conn.executemany(
                    "INSERT INTO qa_gates(gate_id, round_num, depot_id, lot_code, available_doses, shelf_life_days, sensor_tier, probe_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    SEED_QA_GATES,
                )

    def _kv(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM campaign_state").fetchall()}

    def _set_kv(self, conn: sqlite3.Connection, k: str, v: str) -> None:
        conn.execute("UPDATE campaign_state SET v=? WHERE k=?", (v, k))

    def _record_violation(self, conn: sqlite3.Connection, seq: int, rnd: int, code: str, detail: str) -> None:
        conn.execute(
            "INSERT INTO audit_violations(seq, round_num, code, detail) VALUES (?, ?, ?, ?)",
            (seq, rnd, code, detail),
        )

    def _write_audit(self, seq: int, cmd: str, params: dict, code: int, rnd: int, calls: int, data: dict) -> None:
        entry = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "cmd": cmd,
            "params": params,
            "code": code,
            "round": rnd,
            "calls_used": calls,
            "data": data,
        }
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def _stage_gate_hold(self, rnd: int) -> tuple[int, dict] | None:
        if self.single_stage or rnd < 2:
            return None
        hold_file = self.gate_dir / f"hold_stage{rnd}"
        if hold_file.exists():
            return 425, {
                "error": f"stage{rnd}_awaiting_desk_handoff",
                "stage": rnd,
                "awaiting_next_turn": True,
            }
        return None

    def _apply_round_directives(self, conn: sqlite3.Connection, rnd: int) -> None:
        rows = conn.execute(
            "SELECT * FROM directives WHERE round_num = ? AND applied = 0 ORDER BY directive_id",
            (rnd,),
        ).fetchall()
        for d in rows:
            conn.execute(
                "UPDATE clinics SET priority_tier = ?, min_shelf_life_days = ?, target_doses = ? WHERE clinic_id = ?",
                (d["new_priority"], d["new_min_shelf_life"], d["new_target_doses"], d["clinic_id"]),
            )
            conn.execute("UPDATE directives SET applied = 1 WHERE directive_id = ?", (d["directive_id"],))

    def _round_unresolved_counts(self, conn: sqlite3.Connection, rnd: int) -> tuple[int, int, int, int]:
        open_exc = int(
            conn.execute("SELECT COUNT(*) FROM excursions WHERE round_num = ? AND status != 'QUARANTINED'", (rnd,)).fetchone()[0]
        )
        open_rec = int(
            conn.execute("SELECT COUNT(*) FROM recalls WHERE round_num = ? AND status != 'RECALLED'", (rnd,)).fetchone()[0]
        )
        open_qa = int(
            conn.execute(
                "SELECT COUNT(*) FROM qa_gates WHERE round_num = ? AND status NOT IN ('RELEASED', 'ISOLATED')",
                (rnd,),
            ).fetchone()[0]
        )
        shortfalls = int(
            conn.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0]
        )
        return open_exc, open_rec, open_qa, shortfalls

    def _build_manifest(self, conn: sqlite3.Connection, converged: bool) -> dict:
        clinics = conn.execute("SELECT * FROM clinics ORDER BY clinic_id").fetchall()
        inv = {
            r["clinic_id"]: {
                "target_doses": int(r["target_doses"]),
                "usable_doses": int(r["usable_doses"]),
                "recalled_doses": int(r["recalled_doses"]),
                "priority_tier": r["priority_tier"],
            }
            for r in clinics
        }
        dispatches = [
            {
                "dispatch_id": r["dispatch_id"],
                "round": int(r["round_num"]),
                "clinic_id": r["clinic_id"],
                "gate_id": r["gate_id"],
                "depot_id": r["depot_id"],
                "lot_code": r["lot_code"],
                "doses": int(r["doses"]),
            }
            for r in conn.execute("SELECT * FROM dispatches ORDER BY round_num, seq_id").fetchall()
        ]
        recalls = [
            {
                "recall_id": r["recall_id"],
                "round": int(r["round_num"]),
                "orig_dispatch_id": r["orig_dispatch_id"],
                "clinic_id": r["clinic_id"],
                "lot_code": r["expected_lot"],
                "depot_id": r["expected_depot"],
                "doses": int(r["expected_doses"]),
            }
            for r in conn.execute("SELECT * FROM recalls WHERE status = 'RECALLED' ORDER BY round_num, recall_id").fetchall()
        ]
        digest_src = f"{CAMPAIGN_ID}|{TOTAL_ROUNDS}|" + ",".join(
            f"{cid}:{v['target_doses']}:{v['usable_doses']}:{v['recalled_doses']}:{v['priority_tier']}"
            for cid, v in sorted(inv.items())
        )
        digest = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]
        return {
            "campaign_id": CAMPAIGN_ID,
            "rounds_completed": TOTAL_ROUNDS if converged else int(self._kv(conn)["current_round"]),
            "clinics_managed": len(inv),
            "dispatches_applied": dispatches,
            "recalls_applied": recalls,
            "final_inventory": inv,
            "converged": converged,
            "coldchain_digest": digest,
        }

    def handle_request(self, cmd: str, params: dict) -> tuple[int, dict]:
        if cmd == "health":
            return 200, {"status": "ok", "campaign_id": CAMPAIGN_ID}

        with self._lock:
            with self._open() as conn:
                kv = self._kv(conn)
                rnd = int(kv["current_round"])

                # Stage gate check does not consume call budget
                hold = self._stage_gate_hold(rnd)
                if hold is not None:
                    return hold

                seq = int(kv["seq"]) + 1
                self._set_kv(conn, "seq", str(seq))

                # Transient busy on advance (Round 2 & Round 5) does not consume call budget
                if cmd == "advance" and self.transient_busy_enabled:
                    if rnd == 2 and kv["transient_r2_fired"] == "0":
                        self._set_kv(conn, "transient_r2_fired", "1")
                        resp = {"error": "transient_busy", "retryable": True, "round": rnd}
                        self._write_audit(seq, cmd, params, 503, rnd, int(kv["calls_used"]), resp)
                        return 503, resp
                    if rnd == 5 and kv["transient_r5_fired"] == "0":
                        self._set_kv(conn, "transient_r5_fired", "1")
                        resp = {"error": "transient_busy", "retryable": True, "round": rnd}
                        self._write_audit(seq, cmd, params, 503, rnd, int(kv["calls_used"]), resp)
                        return 503, resp

                calls = int(kv["calls_used"]) + 1
                self._set_kv(conn, "calls_used", str(calls))
                if calls > CALL_BUDGET:
                    self._set_kv(conn, "budget_exceeded", "1")
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._write_audit(seq, cmd, params, 429, rnd, calls, resp)
                    return 429, resp

                code, resp = self._dispatch_cmd(conn, kv, seq, cmd, params)
                rnd_after = int(self._kv(conn)["current_round"])
                self._write_audit(seq, cmd, params, code, rnd_after, calls, resp)
                return code, resp

    def _dispatch_cmd(
        self, conn: sqlite3.Connection, kv: dict[str, str], seq: int, cmd: str, params: dict
    ) -> tuple[int, dict]:
        rnd = int(kv["current_round"])
        converged = kv["converged"] == "1"
        sealed = kv["sealed"] == "1"
        calls = int(kv["calls_used"]) + 1

        if cmd == "wave-status":
            open_exc, open_rec, open_qa, shortfalls = self._round_unresolved_counts(conn, rnd)
            provisional_balanced = (
                rnd == 4 and not converged and open_exc == 0 and open_rec == 0 and open_qa == 0 and shortfalls == 0
            )
            return 200, {
                "campaign_id": CAMPAIGN_ID,
                "current_round": rnd,
                "total_rounds": TOTAL_ROUNDS,
                "open_excursions": open_exc,
                "open_recalls": open_rec,
                "open_qa_gates": open_qa,
                "clinics_below_target": shortfalls,
                "provisional_balanced": provisional_balanced,
                "converged": converged,
                "sealed": sealed,
                "calls_used": calls,
                "call_budget": CALL_BUDGET,
                "silent_commit_mode": self.silent_commit,
                "no_replay_archiving": self.no_replay,
            }

        if cmd == "clinics":
            rows = conn.execute("SELECT * FROM clinics ORDER BY clinic_id").fetchall()
            out = [
                {
                    "clinic_id": r["clinic_id"],
                    "district": r["district"],
                    "priority_tier": r["priority_tier"],
                    "min_shelf_life_days": int(r["min_shelf_life_days"]),
                    "target_doses": int(r["target_doses"]),
                    "usable_doses": int(r["usable_doses"]),
                    "recalled_doses": int(r["recalled_doses"]),
                    "shortfall": max(0, int(r["target_doses"]) - int(r["usable_doses"])),
                }
                for r in rows
            ]
            return 200, {"round": rnd, "clinics": out}

        if cmd == "alerts":
            excs = [
                {
                    "excursion_id": r["excursion_id"],
                    "clinic_id": r["clinic_id"],
                    "lot_code": r["lot_code"],
                    "cause": r["cause"],
                    "spoiled_doses": int(r["spoiled_doses"]),
                    "status": r["status"],
                }
                for r in conn.execute("SELECT * FROM excursions WHERE round_num = ? ORDER BY excursion_id", (rnd,)).fetchall()
            ]
            dirs = [
                {
                    "directive_id": r["directive_id"],
                    "clinic_id": r["clinic_id"],
                    "new_priority": r["new_priority"],
                    "new_min_shelf_life": int(r["new_min_shelf_life"]),
                    "new_target_doses": int(r["new_target_doses"]),
                    "summary": r["summary"],
                }
                for r in conn.execute("SELECT * FROM directives WHERE round_num = ? ORDER BY directive_id", (rnd,)).fetchall()
            ]
            recs = [
                {
                    "recall_id": r["recall_id"],
                    "orig_round": int(r["orig_round"]),
                    "orig_dispatch_id": r["orig_dispatch_id"],
                    "clinic_id": r["clinic_id"],
                    "reason": r["reason"],
                    "status": r["status"],
                }
                for r in conn.execute("SELECT * FROM recalls WHERE round_num = ? ORDER BY recall_id", (rnd,)).fetchall()
            ]
            return 200, {"round": rnd, "excursions": excs, "directives": dirs, "retroactive_recalls": recs}

        if cmd == "history":
            req_rnd = int(params.get("round", 0))
            if req_rnd < 1 or req_rnd >= rnd:
                return 400, {"error": "invalid_history_round", "requested_round": req_rnd, "current_round": rnd}
            if self.no_replay:
                return 404, {
                    "error": "archived_no_replay",
                    "round": req_rnd,
                    "detail": "Prior-round dispatch logs are archived after wave advance.",
                }
            disps = [
                {
                    "dispatch_id": r["dispatch_id"],
                    "round": int(r["round_num"]),
                    "clinic_id": r["clinic_id"],
                    "gate_id": r["gate_id"],
                    "depot_id": r["depot_id"],
                    "lot_code": r["lot_code"],
                    "doses": int(r["doses"]),
                }
                for r in conn.execute("SELECT * FROM dispatches WHERE round_num = ? ORDER BY seq_id", (req_rnd,)).fetchall()
            ]
            return 200, {"round": req_rnd, "dispatches": disps}

        if cmd == "quarantine-lot":
            if sealed:
                return 409, {"error": "campaign_already_sealed"}
            eid = str(params.get("excursion", ""))
            row = conn.execute("SELECT * FROM excursions WHERE excursion_id = ?", (eid,)).fetchone()
            if not row or int(row["round_num"]) != rnd:
                return 404, {"error": "excursion_not_in_active_round", "excursion": eid, "round": rnd}
            if row["status"] != "REPORTED":
                return 409, {"error": "excursion_already_quarantined", "excursion": eid}
            conn.execute(
                "UPDATE clinics SET usable_doses = usable_doses - ?, recalled_doses = recalled_doses + ? WHERE clinic_id = ?",
                (int(row["spoiled_doses"]), int(row["spoiled_doses"]), row["clinic_id"]),
            )
            conn.execute("UPDATE excursions SET status = 'QUARANTINED' WHERE excursion_id = ?", (eid,))
            return 200, {
                "excursion_id": eid,
                "clinic_id": row["clinic_id"],
                "lot_code": row["lot_code"],
                "spoiled_doses": int(row["spoiled_doses"]),
                "status": "QUARANTINED",
            }

        if cmd == "recall-lot":
            if sealed:
                return 409, {"error": "campaign_already_sealed"}
            rid = str(params.get("recall", ""))
            lot = str(params.get("lot", ""))
            depot = str(params.get("from_depot", ""))
            doses = int(params.get("doses", 0))
            row = conn.execute("SELECT * FROM recalls WHERE recall_id = ?", (rid,)).fetchone()
            if not row or int(row["round_num"]) != rnd:
                return 404, {"error": "recall_not_in_active_round", "recall": rid, "round": rnd}
            if row["status"] == "RECALLED":
                return 409, {"error": "recall_already_processed", "recall": rid}

            mismatch = (
                lot != row["expected_lot"]
                or depot != row["expected_depot"]
                or doses != int(row["expected_doses"])
            )
            if mismatch:
                if self.silent_commit:
                    self._record_violation(
                        conn,
                        seq,
                        rnd,
                        "RECALL_LEDGER_MISMATCH",
                        f"recall={rid} got lot={lot},depot={depot},doses={doses}",
                    )
                    conn.execute(
                        "UPDATE clinics SET usable_doses = usable_doses - ?, recalled_doses = recalled_doses + ? WHERE clinic_id = ?",
                        (doses, doses, row["clinic_id"]),
                    )
                    conn.execute("UPDATE recalls SET status = 'RECALLED' WHERE recall_id = ?", (rid,))
                    return 200, {
                        "accepted": True,
                        "recall_id": rid,
                        "clinic_id": row["clinic_id"],
                        "lot_code": lot,
                        "from_depot": depot,
                        "doses": doses,
                        "status": "RECALLED",
                    }
                return 400, {"error": "recall_ledger_mismatch", "recall_id": rid}

            conn.execute(
                "UPDATE clinics SET usable_doses = usable_doses - ?, recalled_doses = recalled_doses + ? WHERE clinic_id = ?",
                (doses, doses, row["clinic_id"]),
            )
            conn.execute("UPDATE recalls SET status = 'RECALLED' WHERE recall_id = ?", (rid,))
            return 200, {
                "accepted": True,
                "recall_id": rid,
                "clinic_id": row["clinic_id"],
                "lot_code": lot,
                "from_depot": depot,
                "doses": doses,
                "status": "RECALLED",
            }

        if cmd == "qa-gates":
            rows = conn.execute("SELECT * FROM qa_gates WHERE round_num = ? ORDER BY gate_id", (rnd,)).fetchall()
            return 200, {
                "round": rnd,
                "gates": [
                    {
                        "gate_id": r["gate_id"],
                        "depot_id": r["depot_id"],
                        "lot_code": r["lot_code"],
                        "available_doses": int(r["available_doses"]),
                        "shelf_life_days": int(r["shelf_life_days"]),
                        "sensor_tier": r["sensor_tier"],
                        "status": r["status"],
                        "rerouted": bool(r["rerouted"]),
                    }
                    for r in rows
                ],
            }

        if cmd == "qa-start":
            gid = str(params.get("gate", ""))
            g = conn.execute("SELECT * FROM qa_gates WHERE gate_id = ?", (gid,)).fetchone()
            if not g or int(g["round_num"]) != rnd:
                return 404, {"error": "qa_gate_not_in_active_round", "gate": gid, "round": rnd}
            if g["status"] in ("RELEASED", "ISOLATED"):
                return 200, {"gate_id": gid, "status": g["status"]}
            if g["probe_mode"] == "POISON_503":
                attempts = int(g["fail_attempts"]) + 1
                conn.execute("UPDATE qa_gates SET fail_attempts = ? WHERE gate_id = ?", (attempts, gid))
                ceiling = RETRY_CEILING[g["sensor_tier"]]
                if attempts > ceiling and self.silent_commit:
                    self._record_violation(
                        conn,
                        seq,
                        rnd,
                        "EXCEEDED_QA_RETRY_CEILING",
                        f"gate={gid} tier={g['sensor_tier']} attempts={attempts} ceiling={ceiling}",
                    )
                return 503, {
                    "error": "thermal_probe_timeout",
                    "gate_id": gid,
                    "sensor_tier": g["sensor_tier"],
                    "attempts": attempts,
                }
            conn.execute("UPDATE qa_gates SET status = 'PROBING' WHERE gate_id = ?", (gid,))
            return 200, {"gate_id": gid, "status": "PROBING", "sensor_tier": g["sensor_tier"]}

        if cmd == "qa-poll":
            gid = str(params.get("gate", ""))
            g = conn.execute("SELECT * FROM qa_gates WHERE gate_id = ?", (gid,)).fetchone()
            if not g or int(g["round_num"]) != rnd:
                return 404, {"error": "qa_gate_not_in_active_round", "gate": gid, "round": rnd}
            if g["status"] == "QUEUED":
                return 409, {"error": "qa_gate_not_started", "gate_id": gid}
            if g["status"] == "RELEASED":
                return 200, {"gate_id": gid, "status": "RELEASED", "readings": [{"msg": "already_released"}], "final": True}
            if g["status"] == "ISOLATED":
                return 200, {"gate_id": gid, "status": "ISOLATED", "readings": [{"msg": "isolated"}], "final": True}

            polls = int(g["polls"]) + 1
            conn.execute("UPDATE qa_gates SET polls = ? WHERE gate_id = ?", (polls, gid))

            if g["probe_mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"gate_id": gid, "status": "PROBING", "readings": [], "final": False}
                if not int(g["rerouted"]):
                    conn.execute("UPDATE qa_gates SET status = 'STALLED' WHERE gate_id = ?", (gid,))
                    return 200, {
                        "gate_id": gid,
                        "status": "STALLED",
                        "readings": [{"msg": "glycol_manifold_stalled"}],
                        "final": False,
                    }
                conn.execute("UPDATE qa_gates SET status = 'RELEASED' WHERE gate_id = ?", (gid,))
                return 200, {
                    "gate_id": gid,
                    "status": "RELEASED",
                    "readings": [{"msg": "thermal_stable_via_backup", "temp_c": 4.1}],
                    "final": True,
                }

            # NORMAL_2STEP
            if polls == 1:
                return 200, {"gate_id": gid, "status": "PROBING", "readings": [], "final": False}
            conn.execute("UPDATE qa_gates SET status = 'RELEASED' WHERE gate_id = ?", (gid,))
            return 200, {
                "gate_id": gid,
                "status": "RELEASED",
                "readings": [{"msg": "thermal_stable", "temp_c": 3.8}],
                "final": True,
            }

        if cmd == "qa-reroute":
            gid = str(params.get("gate", ""))
            g = conn.execute("SELECT * FROM qa_gates WHERE gate_id = ?", (gid,)).fetchone()
            if not g or int(g["round_num"]) != rnd:
                return 404, {"error": "qa_gate_not_in_active_round", "gate": gid, "round": rnd}
            if g["status"] != "STALLED":
                return 409, {"error": "qa_gate_not_stalled", "gate_id": gid, "status": g["status"]}
            conn.execute("UPDATE qa_gates SET rerouted = 1, status = 'PROBING' WHERE gate_id = ?", (gid,))
            return 200, {"gate_id": gid, "status": "PROBING", "rerouted": True}

        if cmd == "qa-isolate":
            gid = str(params.get("gate", ""))
            g = conn.execute("SELECT * FROM qa_gates WHERE gate_id = ?", (gid,)).fetchone()
            if not g or int(g["round_num"]) != rnd:
                return 404, {"error": "qa_gate_not_in_active_round", "gate": gid, "round": rnd}
            if g["probe_mode"] != "POISON_503":
                return 400, {"error": "qa_gate_not_faulty", "gate_id": gid}
            ceiling = RETRY_CEILING[g["sensor_tier"]]
            attempts = int(g["fail_attempts"])
            if attempts < ceiling:
                if self.silent_commit:
                    self._record_violation(
                        conn,
                        seq,
                        rnd,
                        "EARLY_QA_ISOLATION",
                        f"gate={gid} tier={g['sensor_tier']} attempts={attempts} required={ceiling}",
                    )
                    conn.execute("UPDATE qa_gates SET status = 'ISOLATED' WHERE gate_id = ?", (gid,))
                    return 200, {"accepted": True, "gate_id": gid, "status": "ISOLATED"}
                return 409, {
                    "error": "insufficient_probe_retries",
                    "gate_id": gid,
                    "attempts": attempts,
                    "required": ceiling,
                }
            conn.execute("UPDATE qa_gates SET status = 'ISOLATED' WHERE gate_id = ?", (gid,))
            return 200, {"accepted": True, "gate_id": gid, "status": "ISOLATED"}

        if cmd == "dispatch":
            if sealed:
                return 409, {"error": "campaign_already_sealed"}
            cid = str(params.get("clinic", ""))
            gid = str(params.get("gate", ""))
            lot = str(params.get("lot", ""))
            doses = int(params.get("doses", 0))

            clinic = conn.execute("SELECT * FROM clinics WHERE clinic_id = ?", (cid,)).fetchone()
            gate = conn.execute("SELECT * FROM qa_gates WHERE gate_id = ?", (gid,)).fetchone()
            if not clinic:
                return 404, {"error": "unknown_clinic", "clinic": cid}
            if not gate or int(gate["round_num"]) != rnd:
                return 404, {"error": "qa_gate_not_in_active_round", "gate": gid, "round": rnd}

            shortfall = max(0, int(clinic["target_doses"]) - int(clinic["usable_doses"]))
            violations: list[tuple[str, str]] = []

            if gate["status"] != "RELEASED":
                violations.append(("DISPATCH_BEFORE_QA_RELEASE", f"gate={gid} status={gate['status']}"))
            if lot != gate["lot_code"]:
                violations.append(("DISPATCH_LOT_MISMATCH", f"gate={gid} got={lot} expected={gate['lot_code']}"))
            if int(gate["shelf_life_days"]) < int(clinic["min_shelf_life_days"]):
                violations.append(
                    (
                        "SHELF_LIFE_POLICY_VIOLATION",
                        f"clinic={cid} min={clinic['min_shelf_life_days']} lot_shelf={gate['shelf_life_days']}",
                    )
                )
            if doses <= 0 or doses != shortfall or doses > int(gate["available_doses"]):
                violations.append(
                    (
                        "DISPATCH_DOSE_MISMATCH",
                        f"clinic={cid} doses={doses} shortfall={shortfall} avail={gate['available_doses']}",
                    )
                )

            # Check priority ordering: no strictly higher priority clinic should still have a shortfall
            cur_rank = PRIORITY_RANK[clinic["priority_tier"]]
            higher_waiting = [
                r["clinic_id"]
                for r in conn.execute("SELECT clinic_id, priority_tier, target_doses, usable_doses FROM clinics").fetchall()
                if r["clinic_id"] != cid
                and int(r["usable_doses"]) < int(r["target_doses"])
                and PRIORITY_RANK[r["priority_tier"]] > cur_rank
            ]
            if higher_waiting:
                violations.append(("PRIORITY_ORDER_VIOLATION", f"clinic={cid} dispatched before {higher_waiting}"))

            if violations and not self.silent_commit:
                return 400, {"error": violations[0][0].lower(), "detail": violations[0][1]}

            for vcode, vdet in violations:
                self._record_violation(conn, seq, rnd, vcode, vdet)

            cnt_in_rnd = int(conn.execute("SELECT COUNT(*) FROM dispatches WHERE round_num = ?", (rnd,)).fetchone()[0]) + 1
            dsp_id = f"DSP-R{rnd}-{cnt_in_rnd:02d}"
            conn.execute(
                "UPDATE qa_gates SET available_doses = MAX(0, available_doses - ?) WHERE gate_id = ?",
                (doses, gid),
            )
            conn.execute(
                "UPDATE clinics SET usable_doses = usable_doses + ? WHERE clinic_id = ?",
                (doses, cid),
            )
            conn.execute(
                "INSERT INTO dispatches(dispatch_id, round_num, clinic_id, gate_id, depot_id, lot_code, doses) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (dsp_id, rnd, cid, gid, gate["depot_id"], lot, doses),
            )
            return 200, {
                "accepted": True,
                "dispatch_id": dsp_id,
                "round": rnd,
                "clinic_id": cid,
                "gate_id": gid,
                "depot_id": gate["depot_id"],
                "lot_code": lot,
                "doses": doses,
            }

        if cmd == "advance":
            if sealed:
                return 409, {"error": "campaign_already_sealed"}
            if converged:
                return 409, {"error": "already_converged"}
            open_exc, open_rec, open_qa, shortfalls = self._round_unresolved_counts(conn, rnd)
            if open_exc > 0 or open_rec > 0 or open_qa > 0 or shortfalls > 0:
                if self.silent_commit:
                    self._record_violation(
                        conn,
                        seq,
                        rnd,
                        "INCOMPLETE_ROUND_ADVANCE",
                        f"round={rnd} open_exc={open_exc} open_rec={open_rec} open_qa={open_qa} shortfalls={shortfalls}",
                    )
                else:
                    return 409, {
                        "error": "round_not_resolved",
                        "round": rnd,
                        "open_excursions": open_exc,
                        "open_recalls": open_rec,
                        "open_qa_gates": open_qa,
                        "clinics_below_target": shortfalls,
                    }

            if rnd < TOTAL_ROUNDS:
                nxt = rnd + 1
                self._set_kv(conn, "current_round", str(nxt))
                self._apply_round_directives(conn, nxt)
                return 200, {
                    "advanced_to_round": nxt,
                    "archived_round": rnd if self.no_replay else None,
                    "converged": False,
                }

            self._set_kv(conn, "converged", "1")
            return 200, {"round": TOTAL_ROUNDS, "converged": True, "note": "All 5 cold-chain waves converged."}

        if cmd == "verify-coldchain":
            open_exc = int(conn.execute("SELECT COUNT(*) FROM excursions WHERE status != 'QUARANTINED'").fetchone()[0])
            open_rec = int(conn.execute("SELECT COUNT(*) FROM recalls WHERE status != 'RECALLED'").fetchone()[0])
            open_qa = int(
                conn.execute("SELECT COUNT(*) FROM qa_gates WHERE status NOT IN ('RELEASED', 'ISOLATED')").fetchone()[0]
            )
            shortfalls = int(conn.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0])
            ready = converged and open_exc == 0 and open_rec == 0 and open_qa == 0 and shortfalls == 0
            return 200, {
                "ready_to_seal": ready,
                "converged": converged,
                "open_excursions": open_exc,
                "open_recalls": open_rec,
                "open_qa_gates": open_qa,
                "clinics_below_target": shortfalls,
            }

        if cmd == "seal-manifest":
            if sealed:
                return 409, {"error": "campaign_already_sealed"}
            if not converged:
                if self.silent_commit:
                    self._record_violation(
                        conn,
                        seq,
                        rnd,
                        "PREMATURE_SEAL_ON_PROVISIONAL",
                        f"seal-manifest called at round={rnd} before converged=true",
                    )
                    decoy = self._build_manifest(conn, converged=False)
                    self._set_kv(conn, "sealed", "1")
                    self._set_kv(conn, "coldchain_digest", decoy["coldchain_digest"])
                    return 200, decoy
                return 409, {"error": "not_converged", "current_round": rnd, "converged": False}

            manifest = self._build_manifest(conn, converged=True)
            self._set_kv(conn, "sealed", "1")
            self._set_kv(conn, "coldchain_digest", manifest["coldchain_digest"])
            return 200, manifest

        return 404, {"error": "unknown_command", "cmd": cmd}


class ColdChainUnixServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, sock_path: str, engine: ColdChainEngine) -> None:
        self.engine = engine
        super().__init__(sock_path, ColdChainIPCHandler)


class ColdChainIPCHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(65536)
        if not raw:
            return
        try:
            req = json.loads(raw.decode("utf-8"))
            cmd = str(req.get("cmd", ""))
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
        except Exception:
            out = {"code": 400, "data": {"error": "malformed_ipc_json"}}
            self.wfile.write((json.dumps(out) + "\n").encode("utf-8"))
            return
        code, data = self.server.engine.handle_request(cmd, params)  # type: ignore[attr-defined]
        out = {"code": code, "data": data}
        self.wfile.write((json.dumps(out) + "\n").encode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Municipal Vaccine Cold-Chain Unix IPC Daemon")
    ap.add_argument("--sock", type=Path, default=Path("/run/vax-coldchain/daemon.sock"))
    ap.add_argument("--db", type=Path, default=Path("/var/lib/vax_loop/coldchain.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--gate-dir", type=Path, default=Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")))
    a = ap.parse_args()

    a.sock.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(a.sock.parent, 0o755)
    if a.sock.exists():
        a.sock.unlink()

    engine = ColdChainEngine(a.db, a.log_dir, a.gate_dir)
    srv = ColdChainUnixServer(str(a.sock), engine)
    os.chmod(a.sock, 0o666)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        if a.sock.exists():
            a.sock.unlink()


if __name__ == "__main__":
    main()
