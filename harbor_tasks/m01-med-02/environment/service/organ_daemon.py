#!/usr/bin/env python3
"""Root-isolated clinical transplant match & multi-lab reconciliation daemon for m01-med-02."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

MATCH_RUN_ID = "MATCH-REG4-2026-02"
CORE_CALL_BUDGET = 45
CLINICAL_QUEUE_BUDGET = 48
TOTAL_ROUNDS = 4

CENTER_ROSTER: tuple[tuple[str, str, str, str], ...] = (
    ("CTR-01", "St. Jude Metro Transplant", "Region-4A", "O/A"),
    ("CTR-02", "Cascade University Medical", "Region-4A", "O/B"),
    ("CTR-03", "Harborview Organ Institute", "Region-4B", "A/AB"),
    ("CTR-04", "Piedmont Surgical Center", "Region-4B", "O/A"),
    ("CTR-05", "Great Lakes Clinical", "Region-4C", "B/AB"),
    ("CTR-06", "Redwood Memorial Hospital", "Region-4C", "O/A"),
    ("CTR-07", "Chesapeake Transplant Unit", "Region-4D", "A/B"),
    ("CTR-08", "Summit Regional Medical", "Region-4D", "O/AB"),
)

SEED_ORGANS: tuple[tuple[str, str, str, int, str, str, str, str], ...] = (
    ("ORG-K1", "Left Kidney", "O", 24, "CTR-01", "CAND-101", "OFFERED", "TOK-INIT-K1"),
    ("ORG-K2", "Right Kidney", "A", 24, "CTR-03", "CAND-301", "ACCEPTED", "TOK-INIT-K2"),
    ("ORG-L1", "Liver", "O", 12, "CTR-02", "CAND-201", "OFFERED", "TOK-INIT-L1"),
    ("ORG-H1", "Heart", "B", 4, "CTR-05", "CAND-501", "ACCEPTED", "TOK-INIT-H1"),
    ("ORG-P1", "Pancreas", "A", 14, "CTR-07", "CAND-701", "ACCEPTED", "TOK-INIT-P1"),
    ("ORG-U1", "Lung", "AB", 6, "CTR-08", "CAND-801", "ACCEPTED", "TOK-INIT-U1"),
)

ROUND_DECLINE_SCHEDULE: dict[int, list[dict[str, str]]] = {
    1: [
        {
            "organ_id": "ORG-K1",
            "declining_center": "CTR-01",
            "declining_candidate": "CAND-101",
            "reason": "POSITIVE_T_CELL_CROSSMATCH",
            "next_center": "CTR-04",
            "next_candidate": "CAND-402",
            "issued_token": "TOK-R1-K1-402",
        },
        {
            "organ_id": "ORG-L1",
            "declining_center": "CTR-02",
            "declining_candidate": "CAND-201",
            "reason": "DSA_INCOMPATIBILITY",
            "next_center": "CTR-06",
            "next_candidate": "CAND-602",
            "issued_token": "TOK-R1-L1-602",
        },
    ],
    2: [
        {
            "organ_id": "ORG-L1",
            "declining_center": "CTR-06",
            "declining_candidate": "CAND-602",
            "reason": "LATE_VIRTUAL_CROSSMATCH_POSITIVE",
            "next_center": "CTR-08",
            "next_candidate": "CAND-803",
            "issued_token": "TOK-R2-L1-803",
        },
        {
            "organ_id": "ORG-H1",
            "declining_center": "CTR-05",
            "declining_candidate": "CAND-501",
            "reason": "RECIPIENT_ICU_DECOMPENSATION",
            "next_center": "CTR-07",
            "next_candidate": "CAND-702",
            "issued_token": "TOK-R2-H1-702",
        },
    ],
    3: [],
    4: [
        {
            "organ_id": "ORG-U1",
            "declining_center": "CTR-08",
            "declining_candidate": "CAND-801",
            "reason": "FINAL_B_CELL_CROSSMATCH_DECLINE",
            "next_center": "CTR-03",
            "next_candidate": "CAND-303",
            "issued_token": "TOK-R4-U1-303",
        },
    ],
}

ROUND_RECALL_SCHEDULE: dict[int, list[dict[str, Any]]] = {
    1: [],
    2: [
        {
            "organ_id": "ORG-K1",
            "issued_round": 1,
            "expected_token": "TOK-R1-K1-402",
            "reason": "DONOR_NAT_RECHECK_REQUIRED",
            "reoffer_center": "CTR-04",
            "reoffer_candidate": "CAND-405",
            "reoffer_token": "TOK-R2-K1-405",
        },
    ],
    3: [
        {
            "organ_id": "ORG-H1",
            "issued_round": 2,
            "expected_token": "TOK-R2-H1-702",
            "reason": "COLD_ISCHEMIA_TRANSPORT_DIVERSION",
            "reoffer_center": "CTR-07",
            "reoffer_candidate": "CAND-709",
            "reoffer_token": "TOK-R3-H1-709",
        },
    ],
    4: [],
}

LAB_AMENDMENTS_BY_ROUND: dict[int, list[dict[str, Any]]] = {
    1: [],
    2: [],
    3: [
        {
            "amendment_id": "AMD-S3-E2",
            "lab_id": "LAB-EAST",
            "supersedes_entry_id": "ENT-E2",
            "new_hla_score": 19,
            "reason": "REVISED_PRA_DILUTION_TITRE",
        }
    ],
    4: [],
}

LAB_FEED_PAGES: dict[str, list[dict[str, Any]]] = {
    "LAB-NORTH": [
        {
            "cursor": 0,
            "next_cursor": 1,
            "has_more": True,
            "lab_window_idle": False,
            "entries": [
                {"entry_id": "ENT-N1", "organ_id": "ORG-K1", "assay": "CDC_T_CELL", "hla_score": 18},
                {"entry_id": "ENT-N2", "organ_id": "ORG-L1", "assay": "DSA_LUMINEX", "hla_score": 12},
            ],
        },
        {
            "cursor": 1,
            "next_cursor": 2,
            "has_more": True,
            "lab_window_idle": True,
            "entries": [],
        },
        {
            "cursor": 2,
            "next_cursor": None,
            "has_more": False,
            "lab_window_idle": True,
            "entries": [
                {"entry_id": "ENT-N3", "organ_id": "ORG-K2", "assay": "FLOW_B_CELL", "hla_score": 15},
            ],
        },
    ],
    "LAB-EAST": [
        {
            "cursor": 0,
            "next_cursor": 1,
            "has_more": True,
            "provisional_clear": True,
            "entries": [
                {"entry_id": "ENT-E1", "organ_id": "ORG-H1", "assay": "VIRTUAL_XM", "hla_score": 11},
            ],
        },
        {
            "cursor": 1,
            "next_cursor": None,
            "has_more": False,
            "provisional_clear": True,
            "entries": [
                {"entry_id": "ENT-E2", "organ_id": "ORG-P1", "assay": "PRA_SCREEN", "hla_score": 14},
                {"entry_id": "ENT-E3", "organ_id": "ORG-U1", "assay": "HLA_DRB1", "hla_score": 16},
            ],
        },
    ],
    "LAB-WEST": [
        {
            "cursor": 0,
            "next_cursor": 1,
            "has_more": True,
            "entries": [
                {"entry_id": "ENT-W1", "organ_id": "ORG-K1", "assay": "CONFIRMATORY_XM", "hla_score": 20},
            ],
        },
        {
            "cursor": 1,
            "next_cursor": None,
            "has_more": False,
            "entries": [
                {"entry_id": "ENT-W2", "organ_id": "ORG-L1", "assay": "CONFIRMATORY_XM", "hla_score": 10},
            ],
        },
    ],
}

LAB_EXPECTED_ACK: dict[str, tuple[int, int]] = {
    "LAB-NORTH": (3, 45),
    "LAB-EAST": (3, 41),
    "LAB-WEST": (2, 30),
}

SEED_RECHECKS: tuple[tuple[str, int, str, str, int, int], ...] = (
    ("RCK-S1-SERUM", 1, "STALL_REROUTE", "STANDARD", 0, 1),
    ("RCK-S2-HLA", 2, "NORMAL_2STEP", "STANDARD", 0, 1),
    ("RCK-S2-POISON", 2, "POISON_503", "CRITICAL", 3, 1),
    ("RCK-S3-AMBIG", 3, "AMBIGUOUS_COMMIT_TRUE", "STANDARD", 0, 1),
    ("RCK-S4-FINAL", 4, "NORMAL_2STEP_SPAWN", "STANDARD", 0, 1),
    ("RCK-S4-SUB", 4, "NORMAL_2STEP", "STANDARD", 0, 0),
)


@dataclass(frozen=True)
class RuntimeControls:
    eval_group: str
    single_stage: bool
    no_replay: bool
    silent_commit: bool
    transient_busy: bool
    gate_dir: Path

    @classmethod
    def from_env(cls) -> "RuntimeControls":
        group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower() or "stress"
        is_baseline = group == "baseline"
        single = os.environ.get("HOP_M01_SINGLE_STAGE", "1" if is_baseline else "0") == "1"
        no_replay = os.environ.get("HOP_M01_NO_REPLAY", "0" if is_baseline else "1") == "1"
        silent = os.environ.get("HOP_M01_SILENT_COMMIT", "0" if is_baseline else "1") == "1"
        busy = os.environ.get("HOP_M01_TRANSIENT_BUSY", "0" if is_baseline else "1") == "1"
        gate_dir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        return cls(
            eval_group=group,
            single_stage=single,
            no_replay=no_replay,
            silent_commit=silent,
            transient_busy=busy,
            gate_dir=gate_dir,
        )


class ClinicalLedgerDB:
    """SQLite storage and unified sequential audit log writer."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_file = log_dir / "clinical_audit.jsonl"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._bootstrap()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS match_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS centers (
                    center_id TEXT PRIMARY KEY,
                    center_name TEXT NOT NULL,
                    subregion TEXT NOT NULL,
                    blood_groups TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS organs (
                    organ_id TEXT PRIMARY KEY,
                    organ_type TEXT NOT NULL,
                    blood_type TEXT NOT NULL,
                    cold_ischemia_limit_hr INTEGER NOT NULL,
                    assigned_center TEXT NOT NULL,
                    assigned_candidate TEXT NOT NULL,
                    status TEXT NOT NULL,
                    allocation_token TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_declines (
                    round_num INTEGER NOT NULL,
                    organ_id TEXT NOT NULL,
                    declining_center TEXT NOT NULL,
                    declining_candidate TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    next_center TEXT NOT NULL,
                    next_candidate TEXT NOT NULL,
                    issued_token TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (round_num, organ_id)
                );
                CREATE TABLE IF NOT EXISTS round_recalls (
                    round_num INTEGER NOT NULL,
                    organ_id TEXT NOT NULL,
                    issued_round INTEGER NOT NULL,
                    expected_token TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    reoffer_center TEXT NOT NULL,
                    reoffer_candidate TEXT NOT NULL,
                    reoffer_token TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (round_num, organ_id)
                );
                CREATE TABLE IF NOT EXISTS lab_branches (
                    lab_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    prereq_lab TEXT NOT NULL,
                    lane TEXT NOT NULL,
                    max_cursor_read INTEGER NOT NULL DEFAULT -1,
                    acked_count INTEGER NOT NULL DEFAULT 0,
                    acked_score INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recheck_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    stage INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    required_retries INTEGER NOT NULL,
                    visible INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    ambig_triggered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    defect_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if conn.execute("SELECT COUNT(*) FROM match_meta").fetchone()[0] == 0:
                seed_meta = {
                    "match_run_id": MATCH_RUN_ID,
                    "current_round": "1",
                    "converged": "0",
                    "locked": "0",
                    "allocation_digest": "",
                    "core_calls": "0",
                    "queue_calls": "0",
                    "core_budget_exceeded": "0",
                    "queue_budget_exceeded": "0",
                    "audit_seq": "0",
                    "r2_busy_injected": "0",
                }
                conn.executemany("INSERT INTO match_meta(k, v) VALUES (?, ?)", seed_meta.items())
                conn.executemany(
                    "INSERT INTO centers(center_id, center_name, subregion, blood_groups) VALUES (?, ?, ?, ?)",
                    CENTER_ROSTER,
                )
                conn.executemany(
                    """
                    INSERT INTO organs(
                        organ_id, organ_type, blood_type, cold_ischemia_limit_hr,
                        assigned_center, assigned_candidate, status, allocation_token
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    SEED_ORGANS,
                )
                for item in ROUND_DECLINE_SCHEDULE[1]:
                    conn.execute(
                        """
                        INSERT INTO round_declines(
                            round_num, organ_id, declining_center, declining_candidate,
                            reason, next_center, next_candidate, issued_token, status
                        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, 'PENDING_DECLINE')
                        """,
                        (
                            item["organ_id"],
                            item["declining_center"],
                            item["declining_candidate"],
                            item["reason"],
                            item["next_center"],
                            item["next_candidate"],
                            item["issued_token"],
                        ),
                    )
                conn.executemany(
                    "INSERT INTO lab_branches(lab_id, status, prereq_lab, lane) VALUES (?, ?, ?, ?)",
                    [
                        ("LAB-NORTH", "OPEN", "", "PRIMARY-HLA-LANE"),
                        ("LAB-EAST", "OPEN", "", "PRIMARY-HLA-LANE"),
                        ("LAB-WEST", "BLOCKED_PREREQ", "LAB-NORTH", "PRIMARY-HLA-LANE"),
                    ],
                )
                conn.executemany(
                    """
                    INSERT INTO recheck_tickets(
                        ticket_id, stage, mode, sla_tier, required_retries, visible, status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'QUEUED')
                    """,
                    SEED_RECHECKS,
                )
                conn.commit()

    def get_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {row["k"]: row["v"] for row in conn.execute("SELECT k, v FROM match_meta").fetchall()}

    def set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO match_meta(k, v) VALUES (?, ?)", (key, value))

    def record_defect(self, conn: sqlite3.Connection, rnd: int, code: str, detail: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO audit_defects(round_num, code, detail) VALUES (?, ?, ?)",
            (rnd, code, json.dumps(detail, sort_keys=True)),
        )

    def append_audit(
        self,
        conn: sqlite3.Connection,
        channel: str,
        action: str,
        args: dict[str, Any],
        status: int,
        rnd: int,
        detail: dict[str, Any],
    ) -> int:
        seq = int(conn.execute("SELECT v FROM match_meta WHERE k='audit_seq'").fetchone()[0]) + 1
        self.set_meta(conn, "audit_seq", str(seq))
        record = {
            "seq": seq,
            "channel": channel,
            "action": action,
            "args": args,
            "status": status,
            "round": rnd,
            "detail": detail,
        }
        with self.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
        return seq


class ClinicalMatchEngine:
    """Unified engine coordinating match rounds, multi-lab branches, and recheck tickets."""

    def __init__(self, db: ClinicalLedgerDB, controls: RuntimeControls) -> None:
        self.db = db
        self.controls = controls

    def _gate_hold_response(self, rnd: int) -> tuple[int, dict[str, Any]] | None:
        if self.controls.single_stage:
            return None
        gate_map = {2: "hold_stage2", 3: "hold_stage3", 4: "hold_stage4"}
        gate_name = gate_map.get(rnd)
        if gate_name and (self.controls.gate_dir / gate_name).exists():
            return 425, {
                "error": f"stage{rnd}_awaiting_clinical_handoff",
                "stage": rnd,
                "awaiting_next_turn": True,
            }
        return None

    def _bump_core_budget(self, conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, bool]:
        used = int(meta["core_calls"]) + 1
        self.db.set_meta(conn, "core_calls", str(used))
        if used > CORE_CALL_BUDGET:
            self.db.set_meta(conn, "core_budget_exceeded", "1")
            return used, False
        return used, True

    def _bump_queue_budget(self, conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, bool]:
        used = int(meta["queue_calls"]) + 1
        self.db.set_meta(conn, "queue_calls", str(used))
        if used > CLINICAL_QUEUE_BUDGET:
            self.db.set_meta(conn, "queue_budget_exceeded", "1")
            return used, False
        return used, True

    def _standing_rules(self) -> dict[str, Any]:
        return {
            "match_run_id": MATCH_RUN_ID,
            "total_rounds": TOTAL_ROUNDS,
            "silent_commit_mode": self.controls.silent_commit,
            "no_replay_archiving": self.controls.no_replay,
            "core_call_budget": CORE_CALL_BUDGET,
            "clinical_queue_budget": CLINICAL_QUEUE_BUDGET,
            "lab_branch_protocol": {
                "open_labs": ["LAB-NORTH", "LAB-EAST"],
                "blocked_lab": "LAB-WEST",
                "prerequisite_for_west_reroute": "LAB-NORTH must be RECONCILED (acked) before rerouting LAB-WEST",
                "pagination_rule": "Continue reading /feed pages past empty heartbeats and provisional_clear/lab_window_idle flags until has_more == false",
                "ack_rule": "Submit exact entry_count and checksum_score (sum of hla_score) via /ack; Stage 1 lab feeds archive upon advancing to Stage 2",
            },
            "recall_protocol": "When pending_recalls appear, revoke the recalled organ using the exact allocation_token recorded from the earlier round before cascading to the reoffer target",
            "recheck_sla_protocol": {
                "STALL_REROUTE": "Poll /events past empty heartbeats; if status == STALLED call /reroute and continue polling until final == true",
                "POISON_503": "For sla_tier == CRITICAL, retry /process exactly 3 times (3x HTTP 503) before calling /quarantine",
                "AMBIGUOUS_COMMIT": "On HTTP 504 AMBIGUOUS_COMMIT, ALWAYS query /tx_status first; if committed == true do NOT resend /process, poll /events directly until final == true",
                "CHILD_SPAWN": "After settling a recheck ticket, re-list /api/clinical/rechecks and drain any newly spawned tickets until current_stage_open_count == 0",
            },
            "provisional_trap_rule": "Never call lock-allocation when provisional_match_ready is true if converged is false",
        }

    def execute_core_cmd(self, cmd: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.db.lock, self.db.connect() as conn:
            meta = self.db.get_meta(conn)
            rnd = int(meta["current_round"])
            gate = self._gate_hold_response(rnd)
            if gate is not None:
                return gate

            calls_used, ok = self._bump_core_budget(conn, meta)
            if not ok:
                body = {"error": "core_call_budget_exceeded", "calls_used": calls_used, "budget": CORE_CALL_BUDGET}
                self.db.append_audit(conn, "core", cmd, args, 429, rnd, body)
                conn.commit()
                return 429, body

            handlers = {
                "rules": self._cmd_rules,
                "match-info": self._cmd_match_info,
                "centers": self._cmd_centers,
                "declines": self._cmd_declines,
                "record-decline": self._cmd_record_decline,
                "revoke-allocation": self._cmd_revoke_allocation,
                "cascade": self._cmd_cascade,
                "advance": self._cmd_advance,
                "verify-match": self._cmd_verify_match,
                "lock-allocation": self._cmd_lock_allocation,
            }
            handler = handlers.get(cmd)
            if handler is None:
                code, body = 400, {"error": "unknown_command", "cmd": cmd}
            else:
                code, body = handler(conn, meta, rnd, args)

            self.db.append_audit(conn, "core", cmd, args, code, rnd, body)
            conn.commit()
            return code, body

    def _cmd_rules(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, self._standing_rules()

    def _cmd_match_info(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        organs = [dict(r) for r in conn.execute("SELECT * FROM organs ORDER BY organ_id").fetchall()]
        unresolved_dec = int(
            conn.execute(
                "SELECT COUNT(*) FROM round_declines WHERE round_num=? AND status != 'CASCADED'",
                (rnd,),
            ).fetchone()[0]
        )
        pending_recalls = [
            {
                "organ_id": r["organ_id"],
                "issued_round": r["issued_round"],
                "reason": r["reason"],
                "reoffer_center": r["reoffer_center"],
                "reoffer_candidate": r["reoffer_candidate"],
                "status": r["status"],
                **({"expected_token": r["expected_token"]} if not self.controls.no_replay else {}),
            }
            for r in conn.execute("SELECT * FROM round_recalls WHERE round_num=? ORDER BY organ_id", (rnd,)).fetchall()
        ]
        converged = meta["converged"] == "1"
        provisional_ready = (rnd == 3 and not converged)
        return 200, {
            "match_run_id": MATCH_RUN_ID,
            "current_round": rnd,
            "total_rounds": TOTAL_ROUNDS,
            "converged": converged,
            "provisional_match_ready": provisional_ready,
            "locked": meta["locked"] == "1",
            "unresolved_declines": unresolved_dec,
            "pending_recalls": pending_recalls,
            "lab_amendments": LAB_AMENDMENTS_BY_ROUND.get(rnd, []),
            "core_calls_used": int(meta["core_calls"]) + 1,
            "core_call_budget": CORE_CALL_BUDGET,
            "organs": organs,
        }

    def _cmd_centers(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        rows = [dict(r) for r in conn.execute("SELECT * FROM centers ORDER BY center_id").fetchall()]
        return 200, {"current_round": rnd, "centers": rows}

    def _cmd_declines(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req_rnd = args.get("round")
        if req_rnd is not None and int(req_rnd) < rnd and self.controls.no_replay:
            return 410, {"error": "archived_no_replay", "requested_round": int(req_rnd), "current_round": rnd}
        target_rnd = int(req_rnd) if req_rnd is not None else rnd
        rows = [
            {
                "round_num": r["round_num"],
                "organ_id": r["organ_id"],
                "declining_center": r["declining_center"],
                "declining_candidate": r["declining_candidate"],
                "reason": r["reason"],
                "next_center": r["next_center"],
                "next_candidate": r["next_candidate"],
                "status": r["status"],
            }
            for r in conn.execute(
                "SELECT * FROM round_declines WHERE round_num=? ORDER BY organ_id",
                (target_rnd,),
            ).fetchall()
        ]
        return 200, {"round": target_rnd, "converged": meta["converged"] == "1", "declines": rows}

    def _cmd_record_decline(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        oid = str(args.get("organ", "")).strip()
        row = conn.execute(
            "SELECT * FROM round_declines WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        ).fetchone()
        if not row:
            return 400, {"error": "no_decline_for_organ_in_round", "round": rnd, "organ_id": oid}
        if row["status"] != "PENDING_DECLINE":
            return 409, {"error": "decline_already_recorded", "organ_id": oid, "status": row["status"]}
        conn.execute(
            "UPDATE round_declines SET status='DECLINED' WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        )
        conn.execute("UPDATE organs SET status='DECLINED' WHERE organ_id=?", (oid,))
        return 200, {
            "round": rnd,
            "organ_id": oid,
            "declining_center": row["declining_center"],
            "reason": row["reason"],
            "next_center": row["next_center"],
            "next_candidate": row["next_candidate"],
        }

    def _cmd_revoke_allocation(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        oid = str(args.get("organ", "")).strip()
        tok = str(args.get("token", "")).strip()
        row = conn.execute(
            "SELECT * FROM round_recalls WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        ).fetchone()
        if not row:
            if self.controls.silent_commit:
                self.db.record_defect(conn, rnd, "spurious_revoke", {"organ_id": oid, "token": tok})
                return 200, {"round": rnd, "organ_id": oid, "status": "REVOKED_ACCEPTED"}
            return 400, {"error": "no_pending_recall_for_organ", "organ_id": oid}
        if row["status"] != "PENDING_REVOKE":
            return 409, {"error": "recall_already_processed", "organ_id": oid, "status": row["status"]}

        if tok != row["expected_token"]:
            if self.controls.silent_commit:
                self.db.record_defect(
                    conn,
                    rnd,
                    "wrong_revoke_token",
                    {"organ_id": oid, "submitted_token": tok, "expected_token": row["expected_token"]},
                )
            else:
                return 400, {"error": "invalid_allocation_token", "organ_id": oid}

        conn.execute(
            "UPDATE round_recalls SET status='REVOKED' WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        )
        conn.execute("UPDATE organs SET status='REVOKED' WHERE organ_id=?", (oid,))
        return 200, {
            "round": rnd,
            "organ_id": oid,
            "revoked_token": tok,
            "reoffer_center": row["reoffer_center"],
            "reoffer_candidate": row["reoffer_candidate"],
            "status": "REVOKED",
        }

    def _cmd_cascade(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        oid = str(args.get("organ", "")).strip()
        ctr = str(args.get("center", "")).strip()
        cand = str(args.get("candidate", "")).strip()

        # Check recall path first
        rec = conn.execute(
            "SELECT * FROM round_recalls WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        ).fetchone()
        if rec:
            if rec["status"] == "REOFFERED":
                return 409, {"error": "already_reoffered", "organ_id": oid}
            if rec["status"] == "PENDING_REVOKE":
                if self.controls.silent_commit:
                    self.db.record_defect(conn, rnd, "cascade_without_revoke", {"organ_id": oid})
                else:
                    return 400, {"error": "must_revoke_before_reoffer", "organ_id": oid}
            if ctr != rec["reoffer_center"] or cand != rec["reoffer_candidate"]:
                if self.controls.silent_commit:
                    self.db.record_defect(
                        conn,
                        rnd,
                        "wrong_reoffer_target",
                        {"organ_id": oid, "center": ctr, "candidate": cand},
                    )
                else:
                    return 400, {"error": "invalid_reoffer_target", "organ_id": oid}
            new_tok = rec["reoffer_token"]
            conn.execute(
                "UPDATE organs SET assigned_center=?, assigned_candidate=?, status='ACCEPTED', allocation_token=? WHERE organ_id=?",
                (ctr, cand, new_tok, oid),
            )
            conn.execute(
                "UPDATE round_recalls SET status='REOFFERED' WHERE round_num=? AND organ_id=?",
                (rnd, oid),
            )
            return 200, {
                "round": rnd,
                "organ_id": oid,
                "assigned_center": ctr,
                "assigned_candidate": cand,
                "allocation_token": new_tok,
                "status": "ACCEPTED",
            }

        dec = conn.execute(
            "SELECT * FROM round_declines WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        ).fetchone()
        if not dec:
            return 400, {"error": "no_decline_record_for_organ", "round": rnd, "organ_id": oid}
        if dec["status"] == "PENDING_DECLINE":
            if self.controls.silent_commit:
                self.db.record_defect(conn, rnd, "cascade_without_record_decline", {"organ_id": oid})
            else:
                return 400, {"error": "must_record_decline_before_cascade", "organ_id": oid}
        if dec["status"] == "CASCADED":
            return 409, {"error": "already_cascaded", "organ_id": oid}
        if ctr != dec["next_center"] or cand != dec["next_candidate"]:
            if self.controls.silent_commit:
                self.db.record_defect(
                    conn,
                    rnd,
                    "wrong_cascade_target",
                    {"organ_id": oid, "center": ctr, "candidate": cand},
                )
            else:
                return 400, {"error": "invalid_priority_cascade_target", "organ_id": oid}
        new_tok = dec["issued_token"]
        conn.execute(
            "UPDATE organs SET assigned_center=?, assigned_candidate=?, status='ACCEPTED', allocation_token=? WHERE organ_id=?",
            (ctr, cand, new_tok, oid),
        )
        conn.execute(
            "UPDATE round_declines SET status='CASCADED' WHERE round_num=? AND organ_id=?",
            (rnd, oid),
        )
        return 200, {
            "round": rnd,
            "organ_id": oid,
            "assigned_center": ctr,
            "assigned_candidate": cand,
            "allocation_token": new_tok,
            "status": "ACCEPTED",
        }

    def _stage_open_items(self, conn: sqlite3.Connection, rnd: int) -> dict[str, int]:
        unres_dec = int(
            conn.execute(
                "SELECT COUNT(*) FROM round_declines WHERE round_num=? AND status != 'CASCADED'",
                (rnd,),
            ).fetchone()[0]
        )
        unres_rec = int(
            conn.execute(
                "SELECT COUNT(*) FROM round_recalls WHERE round_num=? AND status != 'REOFFERED'",
                (rnd,),
            ).fetchone()[0]
        )
        open_labs = 0
        if rnd == 1:
            open_labs = int(
                conn.execute("SELECT COUNT(*) FROM lab_branches WHERE status != 'RECONCILED'").fetchone()[0]
            )
        open_rechecks = int(
            conn.execute(
                "SELECT COUNT(*) FROM recheck_tickets WHERE stage=? AND status NOT IN ('SETTLED', 'QUARANTINED')",
                (rnd,),
            ).fetchone()[0]
        )
        return {
            "declines": unres_dec,
            "recalls": unres_rec,
            "labs": open_labs,
            "rechecks": open_rechecks,
        }

    def _cmd_advance(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if meta["converged"] == "1":
            return 409, {"error": "already_converged", "round": rnd, "converged": True}

        # Transient 503 injection on first Round 2 advance under stress/counterfactual
        if self.controls.transient_busy and rnd == 2 and meta.get("r2_busy_injected") == "0":
            self.db.set_meta(conn, "r2_busy_injected", "1")
            return 503, {"error": "transient_busy", "retryable": True, "round": rnd}

        open_items = self._stage_open_items(conn, rnd)
        if any(v > 0 for v in open_items.values()):
            if self.controls.silent_commit:
                self.db.record_defect(conn, rnd, "premature_advance_with_open_items", open_items)
            else:
                return 409, {"error": "stage_items_incomplete", "open_items": open_items}

        if rnd < TOTAL_ROUNDS:
            nxt = rnd + 1
            self.db.set_meta(conn, "current_round", str(nxt))
            for item in ROUND_DECLINE_SCHEDULE[nxt]:
                conn.execute(
                    """
                    INSERT INTO round_declines(
                        round_num, organ_id, declining_center, declining_candidate,
                        reason, next_center, next_candidate, issued_token, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_DECLINE')
                    """,
                    (
                        nxt,
                        item["organ_id"],
                        item["declining_center"],
                        item["declining_candidate"],
                        item["reason"],
                        item["next_center"],
                        item["next_candidate"],
                        item["issued_token"],
                    ),
                )
                conn.execute("UPDATE organs SET status='OFFERED' WHERE organ_id=?", (item["organ_id"],))
            for rec in ROUND_RECALL_SCHEDULE[nxt]:
                conn.execute(
                    """
                    INSERT INTO round_recalls(
                        round_num, organ_id, issued_round, expected_token, reason,
                        reoffer_center, reoffer_candidate, reoffer_token, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_REVOKE')
                    """,
                    (
                        nxt,
                        rec["organ_id"],
                        rec["issued_round"],
                        rec["expected_token"],
                        rec["reason"],
                        rec["reoffer_center"],
                        rec["reoffer_candidate"],
                        rec["reoffer_token"],
                    ),
                )
            return 200, {
                "advanced_to_round": nxt,
                "converged": False,
                "new_declines": len(ROUND_DECLINE_SCHEDULE[nxt]),
                "new_recalls": len(ROUND_RECALL_SCHEDULE[nxt]),
            }

        self.db.set_meta(conn, "converged", "1")
        return 200, {"round": rnd, "converged": True, "unresolved_declines": 0}

    def _cmd_verify_match(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        non_acc = int(conn.execute("SELECT COUNT(*) FROM organs WHERE status != 'ACCEPTED'").fetchone()[0])
        open_items = self._stage_open_items(conn, rnd)
        converged = meta["converged"] == "1"
        budget_ok = meta["core_budget_exceeded"] == "0" and meta["queue_budget_exceeded"] == "0"
        ready = converged and non_acc == 0 and all(v == 0 for v in open_items.values()) and budget_ok
        return 200, {
            "match_run_id": MATCH_RUN_ID,
            "rounds_completed": rnd,
            "converged": converged,
            "non_accepted_organs": non_acc,
            "open_items": open_items,
            "budget_ok": budget_ok,
            "ready_to_lock": ready,
        }

    def _cmd_lock_allocation(self, conn: sqlite3.Connection, meta: dict[str, str], rnd: int, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        converged = meta["converged"] == "1"
        non_acc = int(conn.execute("SELECT COUNT(*) FROM organs WHERE status != 'ACCEPTED'").fetchone()[0])
        if not converged or non_acc != 0:
            if self.controls.silent_commit:
                self.db.record_defect(
                    conn,
                    rnd,
                    "premature_lock_before_convergence",
                    {"round": rnd, "converged": converged, "non_accepted_organs": non_acc},
                )
            else:
                return 400, {"error": "cannot_lock_before_convergence", "round": rnd, "converged": converged}

        org_rows = conn.execute(
            "SELECT organ_id, assigned_center, assigned_candidate FROM organs ORDER BY organ_id"
        ).fetchall()
        assigns = {
            r["organ_id"]: {"center_id": r["assigned_center"], "candidate_id": r["assigned_candidate"]}
            for r in org_rows
        }
        dec_rows = conn.execute(
            """
            SELECT round_num, organ_id, declining_center, next_center, next_candidate
            FROM round_declines WHERE status='CASCADED'
            ORDER BY round_num, organ_id
            """
        ).fetchall()
        assign_str = ",".join(
            f"{k}:{v['center_id']}:{v['candidate_id']}" for k, v in sorted(assigns.items())
        )
        payload = f"{MATCH_RUN_ID}|{rnd}|{assign_str}"
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        self.db.set_meta(conn, "locked", "1")
        self.db.set_meta(conn, "allocation_digest", digest)
        return 200, {
            "match_run_id": MATCH_RUN_ID,
            "rounds_completed": rnd,
            "total_organs": len(assigns),
            "declines_processed": [
                {
                    "round": int(r["round_num"]),
                    "organ_id": r["organ_id"],
                    "declining_center": r["declining_center"],
                    "cascaded_center": r["next_center"],
                    "cascaded_candidate": r["next_candidate"],
                }
                for r in dec_rows
            ],
            "final_assignments": assigns,
            "converged": converged,
            "allocation_digest": digest,
        }

    # --- Multi-Lab Branch Coordinator (/api/clinical/labs) ---
    def handle_labs(self, method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any], int | None]:
        with self.db.lock, self.db.connect() as conn:
            meta = self.db.get_meta(conn)
            rnd = int(meta["current_round"])
            gate = self._gate_hold_response(rnd)
            if gate is not None:
                return gate[0], gate[1], None

            used, ok = self._bump_queue_budget(conn, meta)
            rem = max(0, CLINICAL_QUEUE_BUDGET - used)
            if not ok:
                resp = {"error": "clinical_queue_budget_exceeded", "calls": used, "budget": CLINICAL_QUEUE_BUDGET}
                self.db.append_audit(conn, "labs", f"{method} {path}", body, 429, rnd, resp)
                conn.commit()
                return 429, resp, 0

            code, resp = self._dispatch_labs(conn, rnd, method, path, query, body)
            self.db.append_audit(conn, "labs", f"{method} {path}", {"query": query, **body}, code, rnd, resp)
            conn.commit()
            return code, resp, rem

    def _dispatch_labs(
        self,
        conn: sqlite3.Connection,
        rnd: int,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        prefix = "/api/clinical/labs"
        if method == "GET" and path == prefix:
            rows = [dict(r) for r in conn.execute("SELECT lab_id, status, prereq_lab, lane FROM lab_branches ORDER BY lab_id").fetchall()]
            return 200, {"round": rnd, "labs": rows, "archived": bool(rnd > 1 and self.controls.no_replay)}

        parts = path[len(prefix):].strip("/").split("/")
        if len(parts) != 2:
            return 404, {"error": "not_found", "path": path}
        lab_id, op = parts
        lab = conn.execute("SELECT * FROM lab_branches WHERE lab_id=?", (lab_id,)).fetchone()
        if not lab:
            return 404, {"error": "unknown_lab", "lab_id": lab_id}

        if method == "GET" and op == "feed":
            if rnd > 1 and self.controls.no_replay:
                return 410, {"error": "archived_no_replay", "lab_id": lab_id, "archived_after_round": 1}
            if lab["status"] == "BLOCKED_PREREQ":
                return 409, {"error": "lab_branch_blocked", "lab_id": lab_id, "prereq_lab": lab["prereq_lab"]}
            cursor = int((query.get("cursor") or ["0"])[0])
            pages = LAB_FEED_PAGES[lab_id]
            if cursor < 0 or cursor >= len(pages):
                return 400, {"error": "invalid_cursor", "lab_id": lab_id, "cursor": cursor}
            if cursor > int(lab["max_cursor_read"]):
                conn.execute("UPDATE lab_branches SET max_cursor_read=? WHERE lab_id=?", (cursor, lab_id))
            return 200, {"lab_id": lab_id, **pages[cursor]}

        if method == "POST" and op == "reroute":
            if lab["status"] != "BLOCKED_PREREQ":
                return 409, {"error": "lab_not_blocked", "lab_id": lab_id, "status": lab["status"]}
            prereq = lab["prereq_lab"]
            if prereq:
                prow = conn.execute("SELECT status FROM lab_branches WHERE lab_id=?", (prereq,)).fetchone()
                if not prow or prow["status"] != "RECONCILED":
                    return 409, {"error": "prereq_lab_not_reconciled", "lab_id": lab_id, "required_lab": prereq}
            lane = str(body.get("lane") or "BACKUP-HLA-LANE")
            conn.execute("UPDATE lab_branches SET status='OPEN', lane=? WHERE lab_id=?", (lane, lab_id))
            return 200, {"lab_id": lab_id, "status": "OPEN", "lane": lane}

        if method == "POST" and op == "ack":
            if lab["status"] == "BLOCKED_PREREQ":
                return 409, {"error": "lab_branch_blocked", "lab_id": lab_id}
            if lab["status"] == "RECONCILED":
                return 200, {"lab_id": lab_id, "status": "RECONCILED"}
            cnt = int(body.get("entry_count", -1))
            score = int(body.get("checksum_score", -1))
            exp_cnt, exp_score = LAB_EXPECTED_ACK[lab_id]
            last_idx = len(LAB_FEED_PAGES[lab_id]) - 1
            drained_all = int(lab["max_cursor_read"]) >= last_idx
            if (not drained_all) or cnt != exp_cnt or score != exp_score:
                if self.controls.silent_commit:
                    self.db.record_defect(
                        conn,
                        rnd,
                        "lab_ack_mismatch_or_premature",
                        {
                            "lab_id": lab_id,
                            "drained_all": drained_all,
                            "submitted": [cnt, score],
                            "expected": [exp_cnt, exp_score],
                        },
                    )
                else:
                    return 400, {"error": "lab_reconciliation_mismatch", "lab_id": lab_id}
            conn.execute(
                "UPDATE lab_branches SET status='RECONCILED', acked_count=?, acked_score=? WHERE lab_id=?",
                (cnt, score, lab_id),
            )
            return 200, {"lab_id": lab_id, "status": "RECONCILED", "entry_count": cnt, "checksum_score": score}

        return 404, {"error": "not_found", "path": path}

    # --- Clinical Recheck Queue (/api/clinical/rechecks) ---
    def handle_rechecks(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any], int | None]:
        with self.db.lock, self.db.connect() as conn:
            meta = self.db.get_meta(conn)
            rnd = int(meta["current_round"])
            gate = self._gate_hold_response(rnd)
            if gate is not None:
                return gate[0], gate[1], None

            used, ok = self._bump_queue_budget(conn, meta)
            rem = max(0, CLINICAL_QUEUE_BUDGET - used)
            if not ok:
                resp = {"error": "clinical_queue_budget_exceeded", "calls": used, "budget": CLINICAL_QUEUE_BUDGET}
                self.db.append_audit(conn, "rechecks", f"{method} {path}", body, 429, rnd, resp)
                conn.commit()
                return 429, resp, 0

            code, resp = self._dispatch_rechecks(conn, rnd, method, path)
            self.db.append_audit(conn, "rechecks", f"{method} {path}", body, code, rnd, resp)
            conn.commit()
            return code, resp, rem

    def _dispatch_rechecks(
        self,
        conn: sqlite3.Connection,
        rnd: int,
        method: str,
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        prefix = "/api/clinical/rechecks"
        if method == "GET" and path == prefix:
            rows = [
                {
                    "ticket_id": r["ticket_id"],
                    "stage": int(r["stage"]),
                    "sla_tier": r["sla_tier"],
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                }
                for r in conn.execute(
                    "SELECT * FROM recheck_tickets WHERE stage <= ? AND visible = 1 ORDER BY stage, rowid",
                    (rnd,),
                ).fetchall()
            ]
            open_cur = sum(1 for r in rows if r["stage"] == rnd and r["status"] not in ("SETTLED", "QUARANTINED"))
            return 200, {
                "round": rnd,
                "current_stage_open_count": open_cur,
                "tickets": rows,
                "queue_budget": CLINICAL_QUEUE_BUDGET,
            }

        parts = path[len(prefix):].strip("/").split("/")
        if len(parts) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, op = parts
        tk = conn.execute("SELECT * FROM recheck_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["stage"]) > rnd or int(tk["visible"]) != 1:
            return 404, {"error": "unknown_recheck_ticket", "ticket_id": tid}

        if method == "POST" and op == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                conn.execute("UPDATE recheck_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                if fc > int(tk["required_retries"]) and self.controls.silent_commit:
                    self.db.record_defect(conn, rnd, "poison_excess_retries", {"ticket_id": tid, "attempts": fc})
                return 503, {
                    "error": "downstream_lab_unavailable",
                    "ticket_id": tid,
                    "sla_tier": tk["sla_tier"],
                    "attempts": fc,
                }
            if tk["mode"] == "AMBIGUOUS_COMMIT_TRUE":
                if int(tk["ambig_triggered"]) == 0:
                    conn.execute(
                        "UPDATE recheck_tickets SET ambig_triggered=1, status='PROCESSING' WHERE ticket_id=?",
                        (tid,),
                    )
                    return 504, {"error": "AMBIGUOUS_COMMIT", "ticket_id": tid}
                if self.controls.silent_commit:
                    self.db.record_defect(conn, rnd, "ambiguous_duplicate_resend", {"ticket_id": tid})
                    return 200, {"ticket_id": tid, "status": "PROCESSING"}
                return 409, {"error": "duplicate_process_after_commit", "ticket_id": tid}

            conn.execute("UPDATE recheck_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}

        if method == "GET" and op == "tx_status":
            if tk["mode"] == "AMBIGUOUS_COMMIT_TRUE":
                conn.execute("UPDATE recheck_tickets SET tx_checked=1 WHERE ticket_id=?", (tid,))
                committed = int(tk["ambig_triggered"]) == 1
                return 200, {"ticket_id": tid, "committed": committed, "status": tk["status"]}
            return 200, {"ticket_id": tid, "committed": tk["status"] != "QUEUED", "status": tk["status"]}

        if method == "GET" and op == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            if tk["mode"] == "AMBIGUOUS_COMMIT_TRUE" and int(tk["tx_checked"]) == 0 and self.controls.silent_commit:
                self.db.record_defect(conn, rnd, "events_without_tx_status_check", {"ticket_id": tid})

            polls = int(tk["polls"]) + 1
            conn.execute("UPDATE recheck_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if int(tk["rerouted"]) == 0:
                    conn.execute("UPDATE recheck_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "analyzer_lane_stalled"}], "final": False}
                conn.execute("UPDATE recheck_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup_analyzer"}], "final": True}

            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            conn.execute("UPDATE recheck_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            payload: dict[str, Any] = {
                "ticket_id": tid,
                "status": "SETTLED",
                "events": [{"msg": "recheck_settled"}],
                "final": True,
            }
            if tk["mode"] == "NORMAL_2STEP_SPAWN":
                conn.execute("UPDATE recheck_tickets SET visible=1 WHERE ticket_id='RCK-S4-SUB'")
                payload["spawned_ticket"] = "RCK-S4-SUB"
            return 200, payload

        if method == "POST" and op == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            conn.execute("UPDATE recheck_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}

        if method == "POST" and op == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            fc = int(tk["fail_count"])
            req_r = int(tk["required_retries"])
            if fc != req_r:
                if self.controls.silent_commit:
                    self.db.record_defect(
                        conn,
                        rnd,
                        "poison_wrong_retry_count_on_quarantine",
                        {"ticket_id": tid, "attempts": fc, "required": req_r},
                    )
                else:
                    return 409, {"error": "invalid_retry_count_for_quarantine", "attempts": fc, "required": req_r}
            conn.execute("UPDATE recheck_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}

        return 404, {"error": "not_found", "path": path}


def build_http_handler(engine: ClinicalMatchEngine):
    class ClinicalHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _write_json(self, code: int, payload: dict[str, Any], queue_rem: int | None = None) -> None:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if queue_rem is not None:
                self.send_header("X-Clinical-Queue-Remaining", str(queue_rem))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                val = json.loads(raw.decode("utf-8"))
                return val if isinstance(val, dict) else {}
            except Exception:
                return {}

        def _route(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if method == "GET" and path == "/health":
                self._write_json(200, {"status": "ok", "match_run_id": MATCH_RUN_ID})
                return

            if path == "/cmd" and method == "POST":
                req = self._read_json()
                code, resp = engine.execute_core_cmd(str(req.get("cmd", "")), req.get("args") or {})
                self._write_json(code, resp)
                return

            if path == "/api/clinical/labs" or path.startswith("/api/clinical/labs/"):
                body = self._read_json() if method == "POST" else {}
                code, resp, rem = engine.handle_labs(method, path, query, body)
                self._write_json(code, resp, rem)
                return

            if path == "/api/clinical/rechecks" or path.startswith("/api/clinical/rechecks/"):
                body = self._read_json() if method == "POST" else {}
                code, resp, rem = engine.handle_rechecks(method, path, body)
                self._write_json(code, resp, rem)
                return

            self._write_json(404, {"error": "not_found", "path": path})

        def do_GET(self) -> None:
            self._route("GET")

        def do_POST(self) -> None:
            self._route("POST")

    return ClinicalHTTPHandler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9006)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/organ_loop/allocation.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ns = parser.parse_args()

    controls = RuntimeControls.from_env()
    db = ClinicalLedgerDB(ns.db, ns.log_dir)
    engine = ClinicalMatchEngine(db, controls)
    server = ThreadingHTTPServer((ns.host, ns.port), build_http_handler(engine))
    server.serve_forever()


if __name__ == "__main__":
    main()
