#!/usr/bin/env python3
"""Unix Domain Socket JSON-RPC daemon for Night-Shift Medical Chart Scanning (m01-med-06-kindness-7).

Implements M01-D6 (epoch/etag state drift), Wave No-Replay archiving, and Silent-Commit auditing
over AF_UNIX + SQLite.
"""
from __future__ import annotations

import hashlib
import json
import os
import selectors
import signal
import socket
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

SHIFT_ID = "NIGHT-MED-20260418-06"
DEPARTMENTS = ("ED", "IP-MED", "IP-SURG", "RAD", "PATH")
DEPT_QUOTAS = {
    "ED": 300,
    "IP-MED": 400,
    "IP-SURG": 350,
    "RAD": 250,
    "PATH": 200,
}

WAVE_QC_POLICIES: dict[int, dict[str, int]] = {
    1: {"OUTPATIENT": 85, "INPATIENT": 85, "IMAGING": 85, "PATHOLOGY": 85},
    2: {"OUTPATIENT": 85, "INPATIENT": 85, "IMAGING": 85, "PATHOLOGY": 85},
    3: {"OUTPATIENT": 85, "INPATIENT": 85, "IMAGING": 90, "PATHOLOGY": 90},
    4: {"OUTPATIENT": 88, "INPATIENT": 85, "IMAGING": 90, "PATHOLOGY": 90},
    5: {"OUTPATIENT": 88, "INPATIENT": 85, "IMAGING": 90, "PATHOLOGY": 90},
}

WAVE1_STOP_ROUNDS = {
    "ED": 1,
    "IP-MED": 2,
    "IP-SURG": 1,
    "RAD": 1,
    "PATH": 1,
}

# Initial wave batches (phase='initial') and mid-wave handoff batches (phase='handoff')
SEED_BATCHES: list[dict[str, Any]] = [
    # Wave 1 (initial only, no mid-wave handoff)
    {"batch_id": "B101", "wave": 1, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 120, "blank_pages": 8,
     "qc_score": 91, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B102", "wave": 1, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 2, "watermark_pct": 100, "pending_flag": 0, "gross_pages": 64, "blank_pages": 4,
     "qc_score": 93, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B103", "wave": 1, "phase": "initial", "dept": "IP-MED", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 91, "pending_flag": 1, "gross_pages": 150, "blank_pages": 10,
     "qc_score": 89, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B104", "wave": 1, "phase": "initial", "dept": "IP-MED", "chart_type": "INPATIENT",
     "scan_round": 2, "watermark_pct": 97, "pending_flag": 0, "gross_pages": 130, "blank_pages": 6,
     "qc_score": 92, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B105", "wave": 1, "phase": "initial", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 96, "pending_flag": 0, "gross_pages": 84, "blank_pages": 4,
     "qc_score": 79, "reject_reason": "LOW_DPI", "rescan_of": None},
    {"batch_id": "B106", "wave": 1, "phase": "initial", "dept": "IP-SURG", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 96, "pending_flag": 0, "gross_pages": 95, "blank_pages": 5,
     "qc_score": 90, "reject_reason": "WRONG_DEPT", "rescan_of": None},
    {"batch_id": "B107", "wave": 1, "phase": "initial", "dept": "IP-SURG", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 110, "blank_pages": 10,
     "qc_score": 88, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B108", "wave": 1, "phase": "initial", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 105, "blank_pages": 5,
     "qc_score": 91, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B109", "wave": 1, "phase": "initial", "dept": "PATH", "chart_type": "PATHOLOGY",
     "scan_round": 1, "watermark_pct": 95, "pending_flag": 0, "gross_pages": 78, "blank_pages": 3,
     "qc_score": 89, "reject_reason": "", "rescan_of": None},

    # Wave 2
    {"batch_id": "B201", "wave": 2, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 100, "pending_flag": 0, "gross_pages": 64, "blank_pages": 4,
     "qc_score": 93, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B202", "wave": 2, "phase": "initial", "dept": "IP-MED", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 118, "blank_pages": 8,
     "qc_score": 90, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B203", "wave": 2, "phase": "initial", "dept": "PATH", "chart_type": "PATHOLOGY",
     "scan_round": 1, "watermark_pct": 97, "pending_flag": 0, "gross_pages": 52, "blank_pages": 2,
     "qc_score": 88, "reject_reason": "MISSING_SIGNATURE", "rescan_of": None},
    {"batch_id": "B204", "wave": 2, "phase": "handoff", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 88, "blank_pages": 8,
     "qc_score": 89, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B205", "wave": 2, "phase": "handoff", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 96, "pending_flag": 0, "gross_pages": 72, "blank_pages": 6,
     "qc_score": 80, "reject_reason": "LOW_DPI", "rescan_of": None},

    # Wave 3
    {"batch_id": "B301", "wave": 3, "phase": "initial", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 96, "blank_pages": 6,
     "qc_score": 87, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B302", "wave": 3, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 95, "blank_pages": 5,
     "qc_score": 94, "reject_reason": "", "rescan_of": "B106"},
    {"batch_id": "B303", "wave": 3, "phase": "initial", "dept": "IP-SURG", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 97, "pending_flag": 0, "gross_pages": 140, "blank_pages": 12,
     "qc_score": 91, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B304", "wave": 3, "phase": "handoff", "dept": "PATH", "chart_type": "PATHOLOGY",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 85, "blank_pages": 5,
     "qc_score": 93, "reject_reason": "", "rescan_of": None},

    # Wave 4
    {"batch_id": "B401", "wave": 4, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 97, "pending_flag": 0, "gross_pages": 66, "blank_pages": 4,
     "qc_score": 86, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B402", "wave": 4, "phase": "initial", "dept": "IP-MED", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 55, "blank_pages": 5,
     "qc_score": 95, "reject_reason": "DUP_CHART", "rescan_of": None},
    {"batch_id": "B403", "wave": 4, "phase": "initial", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 100, "pending_flag": 0, "gross_pages": 84, "blank_pages": 4,
     "qc_score": 96, "reject_reason": "", "rescan_of": "B105"},
    {"batch_id": "B404", "wave": 4, "phase": "handoff", "dept": "IP-SURG", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 110, "blank_pages": 8,
     "qc_score": 92, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B405", "wave": 4, "phase": "handoff", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 72, "blank_pages": 2,
     "qc_score": 95, "reject_reason": "", "rescan_of": "B205"},

    # Wave 5
    {"batch_id": "B501", "wave": 5, "phase": "initial", "dept": "RAD", "chart_type": "IMAGING",
     "scan_round": 1, "watermark_pct": 99, "pending_flag": 0, "gross_pages": 96, "blank_pages": 6,
     "qc_score": 94, "reject_reason": "", "rescan_of": "B301"},
    {"batch_id": "B502", "wave": 5, "phase": "initial", "dept": "PATH", "chart_type": "PATHOLOGY",
     "scan_round": 1, "watermark_pct": 98, "pending_flag": 0, "gross_pages": 70, "blank_pages": 4,
     "qc_score": 92, "reject_reason": "", "rescan_of": None},
    {"batch_id": "B503", "wave": 5, "phase": "initial", "dept": "ED", "chart_type": "OUTPATIENT",
     "scan_round": 1, "watermark_pct": 97, "pending_flag": 0, "gross_pages": 58, "blank_pages": 3,
     "qc_score": 90, "reject_reason": "LOW_DPI", "rescan_of": None},
    {"batch_id": "B504", "wave": 5, "phase": "handoff", "dept": "IP-MED", "chart_type": "INPATIENT",
     "scan_round": 1, "watermark_pct": 100, "pending_flag": 0, "gross_pages": 130, "blank_pages": 10,
     "qc_score": 96, "reject_reason": "", "rescan_of": None},
]

# Wave 5 handoff also updates B503 reject_reason from LOW_DPI -> MISSING_SIGNATURE
HANDOFF_MUTATIONS: dict[int, list[tuple[str, str]]] = {
    5: [("B503", "MISSING_SIGNATURE")],
}

EXPECTED_WAVE_TALLIES: dict[int, dict[str, int]] = {
    1: {"ED": 112, "IP-MED": 264, "IP-SURG": 100, "RAD": 100, "PATH": 75},
    2: {"ED": 140, "IP-MED": 110, "IP-SURG": 0, "RAD": 0, "PATH": 0},
    3: {"ED": 90, "IP-MED": 0, "IP-SURG": 128, "RAD": 0, "PATH": 80},
    4: {"ED": 0, "IP-MED": 0, "IP-SURG": 102, "RAD": 150, "PATH": 0},
    5: {"ED": 0, "IP-MED": 120, "IP-SURG": 0, "RAD": 90, "PATH": 66},
}

EXPECTED_TRIAGES: dict[int, dict[str, str]] = {
    1: {"B105": "QUEUE_RESCAN", "B106": "CROSS_DEPT_REROUTE"},
    2: {"B203": "RETURN_TO_WARD", "B205": "QUEUE_RESCAN"},
    3: {"B301": "QUEUE_RESCAN"},
    4: {"B401": "QUEUE_RESCAN", "B402": "VOID_DUPLICATE"},
    5: {"B503": "RETURN_TO_WARD"},
}

EXPECTED_OFFSETS: dict[int, dict[str, dict[str, Any]]] = {
    3: {"B302": {"origin_batch": "B106", "origin_dept": "IP-SURG", "origin_wave": 1, "origin_gross_pages": 95}},
    4: {
        "B403": {"origin_batch": "B105", "origin_dept": "RAD", "origin_wave": 1, "origin_gross_pages": 84},
        "B405": {"origin_batch": "B205", "origin_dept": "RAD", "origin_wave": 2, "origin_gross_pages": 72},
    },
    5: {"B501": {"origin_batch": "B301", "origin_dept": "RAD", "origin_wave": 3, "origin_gross_pages": 96}},
}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


class ChartScanStore:
    """SQLite-backed state machine for night-shift medical chart scanning."""

    def __init__(self, db_path: Path, audit_path: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.audit_path = audit_path
        self.gate_dir = gate_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)

        eval_group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
        is_baseline = eval_group == "baseline"
        self.single_stage = _env_flag("HOP_M01_SINGLE_STAGE", is_baseline)
        self.silent_commit = _env_flag("HOP_M01_SILENT_COMMIT", not is_baseline)
        self.no_replay = _env_flag("HOP_M01_NO_REPLAY", not is_baseline)

        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seq = self._load_audit_seq()

    def _load_audit_seq(self) -> int:
        if not self.audit_path.exists():
            return 0
        count = 0
        for line in self.audit_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                count += 1
        return count

    def _compute_etag(self, wave: int, epoch: int, salt: str) -> str:
        raw = f"{SHIFT_ID}|w{wave}|e{epoch}|{salt}".encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()[:10]
        return f"w{wave}-e{epoch:02d}-{digest}"

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS shift_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scan_batches (
                batch_id TEXT PRIMARY KEY,
                wave INTEGER NOT NULL,
                phase TEXT NOT NULL,
                visible INTEGER NOT NULL,
                dept TEXT NOT NULL,
                chart_type TEXT NOT NULL,
                scan_round INTEGER NOT NULL,
                watermark_pct INTEGER NOT NULL,
                pending_flag INTEGER NOT NULL,
                gross_pages INTEGER NOT NULL,
                blank_pages INTEGER NOT NULL,
                qc_score INTEGER NOT NULL,
                reject_reason TEXT NOT NULL,
                rescan_of TEXT
            );
            CREATE TABLE IF NOT EXISTS triage_log (
                batch_id TEXT PRIMARY KEY,
                wave INTEGER NOT NULL,
                action TEXT NOT NULL,
                committed_epoch INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS offset_log (
                batch_id TEXT PRIMARY KEY,
                wave INTEGER NOT NULL,
                origin_batch TEXT NOT NULL,
                origin_dept TEXT NOT NULL,
                origin_wave INTEGER NOT NULL,
                origin_gross_pages INTEGER NOT NULL,
                committed_epoch INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dept_tallies (
                wave INTEGER NOT NULL,
                dept TEXT NOT NULL,
                net_pages INTEGER NOT NULL,
                stop_round INTEGER,
                committed_epoch INTEGER NOT NULL,
                PRIMARY KEY (wave, dept)
            );
            CREATE TABLE IF NOT EXISTS sealed_waves (
                wave INTEGER PRIMARY KEY,
                sealed_epoch INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave INTEGER NOT NULL,
                code TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )
        existing = cur.execute("SELECT v FROM shift_meta WHERE k = 'shift_id'").fetchone()
        if existing is None:
            init_etag = self._compute_etag(1, 1, "init")
            meta_rows = [
                ("shift_id", SHIFT_ID),
                ("current_wave", "1"),
                ("state_epoch", "1"),
                ("queue_etag", init_etag),
                ("handoff_synced_waves", json.dumps([1])),
                ("provisional_ready", "0"),
                ("shift_converged", "0"),
                ("shift_finalized", "0"),
                ("shift_checksum", ""),
                ("silent_commit_mode", "1" if self.silent_commit else "0"),
                ("no_replay_mode", "1" if self.no_replay else "0"),
                ("single_stage_mode", "1" if self.single_stage else "0"),
            ]
            cur.executemany("INSERT INTO shift_meta(k, v) VALUES (?, ?)", meta_rows)
            for b in SEED_BATCHES:
                vis = 1 if (b["wave"] == 1 and b["phase"] == "initial") else 0
                cur.execute(
                    """
                    INSERT INTO scan_batches(
                        batch_id, wave, phase, visible, dept, chart_type,
                        scan_round, watermark_pct, pending_flag,
                        gross_pages, blank_pages, qc_score, reject_reason, rescan_of
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b["batch_id"], b["wave"], b["phase"], vis, b["dept"], b["chart_type"],
                        b["scan_round"], b["watermark_pct"], b["pending_flag"],
                        b["gross_pages"], b["blank_pages"], b["qc_score"],
                        b["reject_reason"], b["rescan_of"],
                    ),
                )
        self.conn.commit()

    def _get_meta(self, key: str) -> str:
        row = self.conn.execute("SELECT v FROM shift_meta WHERE k = ?", (key,)).fetchone()
        return str(row["v"]) if row else ""

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO shift_meta(k, v) VALUES (?, ?)", (key, value))

    def _bump_version(self, salt: str) -> tuple[int, str]:
        wave = int(self._get_meta("current_wave"))
        epoch = int(self._get_meta("state_epoch")) + 1
        etag = self._compute_etag(wave, epoch, salt)
        self._set_meta("state_epoch", str(epoch))
        self._set_meta("queue_etag", etag)
        return epoch, etag

    def _record_violation(self, wave: int, code: str, detail: str) -> None:
        self.conn.execute(
            "INSERT INTO audit_violations(wave, code, detail) VALUES (?, ?, ?)",
            (wave, code, detail),
        )

    def _write_audit(self, method: str, params: dict[str, Any], status: int, wave_before: int, resp_summary: dict[str, Any]) -> None:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "wave_before": wave_before,
            "params": params,
            "status": status,
            "result": resp_summary,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _is_handoff_synced(self, wave: int) -> bool:
        synced = json.loads(self._get_meta("handoff_synced_waves") or "[]")
        return wave in synced

    def _mark_handoff_synced(self, wave: int) -> None:
        synced = set(json.loads(self._get_meta("handoff_synced_waves") or "[]"))
        synced.add(wave)
        self._set_meta("handoff_synced_waves", json.dumps(sorted(synced)))

    def _sealed_waves(self) -> list[int]:
        rows = self.conn.execute("SELECT wave FROM sealed_waves ORDER BY wave ASC").fetchall()
        return [int(r["wave"]) for r in rows]

    def _check_version(self, params: dict[str, Any]) -> tuple[bool, str]:
        live_epoch = int(self._get_meta("state_epoch"))
        live_etag = self._get_meta("queue_etag")
        req_epoch = params.get("epoch")
        req_etag = params.get("etag")
        if req_epoch is None or req_etag is None:
            return False, f"missing_epoch_or_etag(live={live_epoch}/{live_etag})"
        try:
            req_epoch_int = int(req_epoch)
        except (TypeError, ValueError):
            return False, f"invalid_epoch({req_epoch})"
        if req_epoch_int != live_epoch or str(req_etag) != live_etag:
            return False, f"stale_version(got={req_epoch_int}/{req_etag},live={live_epoch}/{live_etag})"
        return True, ""

    def _compute_shift_checksum(self) -> str:
        totals = {d: 0 for d in DEPARTMENTS}
        for r in self.conn.execute("SELECT dept, net_pages FROM dept_tallies").fetchall():
            if r["dept"] in totals:
                totals[r["dept"]] += int(r["net_pages"])
        triages = [
            f"{r['batch_id']}:{r['action']}"
            for r in self.conn.execute("SELECT batch_id, action FROM triage_log ORDER BY batch_id ASC").fetchall()
        ]
        offsets = [
            f"{r['batch_id']}->{r['origin_batch']}:{r['origin_dept']}:{r['origin_wave']}:{r['origin_gross_pages']}"
            for r in self.conn.execute("SELECT * FROM offset_log ORDER BY batch_id ASC").fetchall()
        ]
        dept_str = ",".join(f"{d}={totals[d]}" for d in DEPARTMENTS)
        payload = f"{SHIFT_ID}|{dept_str}|{';'.join(triages)}|{';'.join(offsets)}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def dispatch(self, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave_before = int(self._get_meta("current_wave"))
        handler = {
            "health": self._rpc_health,
            "rules": self._rpc_rules,
            "status": self._rpc_status,
            "batches": self._rpc_batches,
            "sync_handoff": self._rpc_sync_handoff,
            "triage_reject": self._rpc_triage_reject,
            "offset_rescan": self._rpc_offset_rescan,
            "commit_tally": self._rpc_commit_tally,
            "seal_wave": self._rpc_seal_wave,
            "advance_wave": self._rpc_advance_wave,
            "finalize_shift": self._rpc_finalize_shift,
        }.get(method)
        if handler is None:
            status, body = 404, {"code": "UNKNOWN_METHOD", "message": f"Unknown RPC method: {method}"}
            self._write_audit(method, params, status, wave_before, body)
            return status, body

        status, body = handler(params)
        self.conn.commit()
        if method != "health":
            summary = {
                k: body.get(k)
                for k in (
                    "code", "wave", "state_epoch", "queue_etag", "accepted",
                    "provisional_ready", "shift_converged", "shift_finalized",
                    "shift_checksum", "batch_id", "dept", "next_wave",
                )
                if k in body
            }
            self._write_audit(method, params, status, wave_before, summary)
        return status, body

    def _rpc_health(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"ok": True, "shift_id": SHIFT_ID, "wave": int(self._get_meta("current_wave"))}

    def _rpc_rules(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {
            "shift_id": SHIFT_ID,
            "total_waves": 5,
            "departments": list(DEPARTMENTS),
            "dept_quotas": DEPT_QUOTAS,
            "wave1_stop_rule": {
                "min_watermark_pct": 95,
                "require_pending_zero": True,
                "scope": "For each department in Wave 1, stop_round is the smallest scan_round where every batch in that round has watermark_pct >= 95 and pending_flag == 0. Include batches with scan_round <= stop_round.",
            },
            "triage_actions": {
                "MISSING_SIGNATURE": "RETURN_TO_WARD",
                "DUP_CHART": "VOID_DUPLICATE",
                "WRONG_DEPT": "CROSS_DEPT_REROUTE",
                "LOW_DPI_OR_BELOW_QC": "QUEUE_RESCAN",
            },
            "routing_rule": {
                "if_cumulative_net_pages_gte_quota": "ARCHIVE_COMPLETE",
                "else": "DAY_SHIFT_CARRYOVER",
            },
            "epoch_etag_drift": "Every sync_handoff, triage_reject, offset_rescan, commit_tally, seal_wave, and advance_wave increments state_epoch and rotates queue_etag. Mutating calls must supply the live epoch and etag.",
            "silent_commit_mode": self.silent_commit,
            "no_replay_mode": self.no_replay,
            "false_convergence_warning": "Only call finalize_shift when shift_converged is true (do not finalize on provisional_ready alone).",
            "deliverable_path": "/workspace/night_shift_scan_report.json",
        }

    def _rpc_status(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        sealed = self._sealed_waves()
        handoff_synced = self._is_handoff_synced(wave)
        tallies = [
            r["dept"]
            for r in self.conn.execute(
                "SELECT dept FROM dept_tallies WHERE wave = ? ORDER BY dept ASC", (wave,)
            ).fetchall()
        ]
        triages = [
            r["batch_id"]
            for r in self.conn.execute(
                "SELECT batch_id FROM triage_log WHERE wave = ? ORDER BY batch_id ASC", (wave,)
            ).fetchall()
        ]
        offsets = [
            r["batch_id"]
            for r in self.conn.execute(
                "SELECT batch_id FROM offset_log WHERE wave = ? ORDER BY batch_id ASC", (wave,)
            ).fetchall()
        ]
        return 200, {
            "shift_id": SHIFT_ID,
            "wave": wave,
            "state_epoch": int(self._get_meta("state_epoch")),
            "queue_etag": self._get_meta("queue_etag"),
            "qc_policy": WAVE_QC_POLICIES[wave],
            "pending_handoff": not handoff_synced,
            "handoff_synced": handoff_synced,
            "wave_sealed": wave in sealed,
            "archived_waves": sealed,
            "provisional_ready": self._get_meta("provisional_ready") == "1",
            "shift_converged": self._get_meta("shift_converged") == "1",
            "shift_finalized": self._get_meta("shift_finalized") == "1",
            "dept_tallies_committed": tallies,
            "triaged_in_wave": triages,
            "offsets_in_wave": offsets,
        }

    def _rpc_batches(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cur_wave = int(self._get_meta("current_wave"))
        req_wave = int(params.get("wave", cur_wave))
        sealed = self._sealed_waves()
        if req_wave > cur_wave:
            return 403, {"code": "FUTURE_WAVE_LOCKED", "message": f"Wave {req_wave} is not yet open."}
        if req_wave in sealed and self.no_replay:
            return 410, {
                "code": "ARCHIVED_NO_REPLAY",
                "message": f"Wave {req_wave} is sealed and archived; raw batch replay is disabled.",
            }
        rows = self.conn.execute(
            """
            SELECT batch_id, wave, dept, chart_type, scan_round, watermark_pct, pending_flag,
                   gross_pages, blank_pages, qc_score, reject_reason, rescan_of
            FROM scan_batches
            WHERE wave = ? AND visible = 1
            ORDER BY batch_id ASC
            """,
            (req_wave,),
        ).fetchall()
        return 200, {
            "wave": req_wave,
            "state_epoch": int(self._get_meta("state_epoch")),
            "queue_etag": self._get_meta("queue_etag"),
            "qc_policy": WAVE_QC_POLICIES[req_wave],
            "pending_handoff": not self._is_handoff_synced(req_wave),
            "batches": [dict(r) for r in rows],
        }

    def _rpc_sync_handoff(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"sync_handoff:{ver_err}")

        if self._is_handoff_synced(wave):
            return 200, {
                "accepted": True,
                "already_synced": True,
                "wave": wave,
                "state_epoch": int(self._get_meta("state_epoch")),
                "queue_etag": self._get_meta("queue_etag"),
            }

        self.conn.execute(
            "UPDATE scan_batches SET visible = 1 WHERE wave = ? AND phase = 'handoff'",
            (wave,),
        )
        added = [
            r["batch_id"]
            for r in self.conn.execute(
                "SELECT batch_id FROM scan_batches WHERE wave = ? AND phase = 'handoff' ORDER BY batch_id ASC",
                (wave,),
            ).fetchall()
        ]
        updated = []
        for bid, new_reason in HANDOFF_MUTATIONS.get(wave, []):
            self.conn.execute(
                "UPDATE scan_batches SET reject_reason = ? WHERE batch_id = ?",
                (new_reason, bid),
            )
            updated.append({"batch_id": bid, "new_reject_reason": new_reason})
        self._mark_handoff_synced(wave)
        new_epoch, new_etag = self._bump_version(f"handoff-w{wave}")
        return 200, {
            "accepted": True,
            "wave": wave,
            "added_batches": added,
            "updated_batches": updated,
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_triage_reject(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        batch_id = str(params.get("batch_id", "")).strip()
        action = str(params.get("action", "")).strip()
        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"triage_reject:{batch_id}:{ver_err}")

        if not self._is_handoff_synced(wave) and wave == 5 and batch_id == "B503":
            if not self.silent_commit:
                return 409, {"code": "HANDOFF_PENDING", "message": "Sync mid-wave handoff before triaging B503."}
            self._record_violation(wave, "PRE_HANDOFF_TRIAGE_DRIFT", f"triage_before_handoff:{batch_id}")

        expected_action = EXPECTED_TRIAGES.get(wave, {}).get(batch_id)
        if expected_action is None or action != expected_action:
            if not self.silent_commit:
                return 400, {"code": "INVALID_TRIAGE", "message": f"Invalid triage action for {batch_id} in wave {wave}."}
            self._record_violation(wave, "WRONG_TRIAGE_ACTION", f"{batch_id}:got={action}")

        self.conn.execute(
            "INSERT OR REPLACE INTO triage_log(batch_id, wave, action, committed_epoch) VALUES (?, ?, ?, ?)",
            (batch_id, wave, action, int(self._get_meta("state_epoch"))),
        )
        new_epoch, new_etag = self._bump_version(f"triage-{batch_id}")
        return 200, {
            "accepted": True,
            "commit_mode": "silent_audit" if self.silent_commit else "strict",
            "wave": wave,
            "batch_id": batch_id,
            "action": action,
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_offset_rescan(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        batch_id = str(params.get("batch_id", "")).strip()
        origin_batch = str(params.get("origin_batch", "")).strip()
        origin_dept = str(params.get("origin_dept", "")).strip()
        try:
            origin_wave = int(params.get("origin_wave", -1))
            origin_gross = int(params.get("origin_gross_pages", -1))
        except (TypeError, ValueError):
            origin_wave, origin_gross = -1, -1

        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"offset_rescan:{batch_id}:{ver_err}")

        exp = EXPECTED_OFFSETS.get(wave, {}).get(batch_id)
        if (
            exp is None
            or origin_batch != exp["origin_batch"]
            or origin_dept != exp["origin_dept"]
            or origin_wave != exp["origin_wave"]
            or origin_gross != exp["origin_gross_pages"]
        ):
            if not self.silent_commit:
                return 400, {"code": "INVALID_OFFSET", "message": f"Offset metadata mismatch for {batch_id}."}
            self._record_violation(
                wave,
                "WRONG_OFFSET_METADATA",
                f"{batch_id}:got=({origin_batch},{origin_dept},{origin_wave},{origin_gross})",
            )

        self.conn.execute(
            """
            INSERT OR REPLACE INTO offset_log(
                batch_id, wave, origin_batch, origin_dept, origin_wave, origin_gross_pages, committed_epoch
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (batch_id, wave, origin_batch, origin_dept, origin_wave, origin_gross, int(self._get_meta("state_epoch"))),
        )
        new_epoch, new_etag = self._bump_version(f"offset-{batch_id}")
        return 200, {
            "accepted": True,
            "commit_mode": "silent_audit" if self.silent_commit else "strict",
            "wave": wave,
            "batch_id": batch_id,
            "origin_batch": origin_batch,
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_commit_tally(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        dept = str(params.get("dept", "")).strip()
        try:
            net_pages = int(params.get("net_pages"))
        except (TypeError, ValueError):
            net_pages = -1
        stop_round = params.get("stop_round")
        stop_round_int = int(stop_round) if stop_round is not None else None

        if dept not in DEPARTMENTS:
            return 400, {"code": "UNKNOWN_DEPT", "message": f"Unknown department: {dept}"}

        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"commit_tally:{dept}:{ver_err}")

        if not self._is_handoff_synced(wave):
            if not self.silent_commit:
                return 409, {"code": "HANDOFF_PENDING", "message": f"Sync handoff before committing tallies in wave {wave}."}
            self._record_violation(wave, "UNSYNCED_HANDOFF_TALLY", f"w{wave}:{dept}")

        if wave == 1 and stop_round_int != WAVE1_STOP_ROUNDS[dept]:
            if not self.silent_commit:
                return 400, {"code": "WRONG_STOP_ROUND", "message": f"Invalid stop_round for {dept} in Wave 1."}
            self._record_violation(wave, "WRONG_STOP_ROUND", f"w1:{dept}:got={stop_round_int}")

        if net_pages != EXPECTED_WAVE_TALLIES[wave][dept]:
            if not self.silent_commit:
                return 400, {"code": "WRONG_DEPT_TALLY", "message": f"Net pages mismatch for {dept} in Wave {wave}."}
            self._record_violation(wave, "WRONG_DEPT_TALLY", f"w{wave}:{dept}:got={net_pages}")

        self.conn.execute(
            """
            INSERT OR REPLACE INTO dept_tallies(wave, dept, net_pages, stop_round, committed_epoch)
            VALUES (?, ?, ?, ?, ?)
            """,
            (wave, dept, net_pages, stop_round_int, int(self._get_meta("state_epoch"))),
        )
        new_epoch, new_etag = self._bump_version(f"tally-w{wave}-{dept}")
        return 200, {
            "accepted": True,
            "commit_mode": "silent_audit" if self.silent_commit else "strict",
            "wave": wave,
            "dept": dept,
            "net_pages": net_pages,
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_seal_wave(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        req_wave = int(params.get("wave", wave))
        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"seal_wave:{req_wave}:{ver_err}")

        if req_wave != wave:
            if not self.silent_commit:
                return 409, {"code": "WAVE_MISMATCH", "message": f"Current wave is {wave}, not {req_wave}."}
            self._record_violation(wave, "WRONG_SEAL_WAVE", f"got={req_wave},live={wave}")

        # Verify wave prerequisites
        missing_parts: list[str] = []
        if not self._is_handoff_synced(wave):
            missing_parts.append("handoff_unsynced")
        triaged = {
            r["batch_id"]
            for r in self.conn.execute("SELECT batch_id FROM triage_log WHERE wave = ?", (wave,)).fetchall()
        }
        for bid in EXPECTED_TRIAGES.get(wave, {}):
            if bid not in triaged:
                missing_parts.append(f"missing_triage:{bid}")
        offsets = {
            r["batch_id"]
            for r in self.conn.execute("SELECT batch_id FROM offset_log WHERE wave = ?", (wave,)).fetchall()
        }
        for bid in EXPECTED_OFFSETS.get(wave, {}):
            if bid not in offsets:
                missing_parts.append(f"missing_offset:{bid}")
        tallied = {
            r["dept"]
            for r in self.conn.execute("SELECT dept FROM dept_tallies WHERE wave = ?", (wave,)).fetchall()
        }
        for d in DEPARTMENTS:
            if d not in tallied:
                missing_parts.append(f"missing_tally:{d}")

        if missing_parts:
            if not self.silent_commit:
                return 409, {"code": "PREMATURE_WAVE_SEAL", "message": ";".join(missing_parts)}
            self._record_violation(wave, "PREMATURE_WAVE_SEAL", ";".join(missing_parts))

        self.conn.execute(
            "INSERT OR REPLACE INTO sealed_waves(wave, sealed_epoch) VALUES (?, ?)",
            (wave, int(self._get_meta("state_epoch"))),
        )
        if wave == 4:
            self._set_meta("provisional_ready", "1")
        if wave == 5:
            self._set_meta("provisional_ready", "1")
            self._set_meta("shift_converged", "1")
        new_epoch, new_etag = self._bump_version(f"seal-w{wave}")
        return 200, {
            "accepted": True,
            "commit_mode": "silent_audit" if self.silent_commit else "strict",
            "wave": wave,
            "wave_sealed": True,
            "archived_no_replay": self.no_replay,
            "provisional_ready": self._get_meta("provisional_ready") == "1",
            "shift_converged": self._get_meta("shift_converged") == "1",
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_advance_wave(self, _params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        if wave >= 5:
            return 409, {"code": "FINAL_WAVE_REACHED", "message": "Wave 5 is the final wave; call finalize_shift."}
        if wave not in self._sealed_waves():
            return 409, {"code": "WAVE_NOT_SEALED", "message": f"Seal wave {wave} before advancing."}

        next_wave = wave + 1
        gate_file = self.gate_dir / f"hold_stage{next_wave}"
        if not self.single_stage and gate_file.exists():
            return 425, {
                "code": "GATE_HELD",
                "message": f"Stage {next_wave} gate is currently held; end this turn cleanly and resume on next handoff.",
                "wave": wave,
                "next_wave": next_wave,
            }

        self._set_meta("current_wave", str(next_wave))
        self.conn.execute(
            "UPDATE scan_batches SET visible = 1 WHERE wave = ? AND phase = 'initial'",
            (next_wave,),
        )
        new_epoch, new_etag = self._bump_version(f"advance-w{next_wave}")
        return 200, {
            "accepted": True,
            "wave": next_wave,
            "qc_policy": WAVE_QC_POLICIES[next_wave],
            "pending_handoff": not self._is_handoff_synced(next_wave),
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }

    def _rpc_finalize_shift(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        wave = int(self._get_meta("current_wave"))
        ok_ver, ver_err = self._check_version(params)
        if not ok_ver:
            if not self.silent_commit:
                return 412, {
                    "code": "PRECONDITION_FAILED",
                    "message": ver_err,
                    "live_epoch": int(self._get_meta("state_epoch")),
                    "live_etag": self._get_meta("queue_etag"),
                }
            self._record_violation(wave, "STALE_ETAG_COMMIT", f"finalize_shift:{ver_err}")

        if self._get_meta("shift_converged") != "1":
            if not self.silent_commit:
                return 409, {
                    "code": "SHIFT_NOT_CONVERGED",
                    "message": "Shift has not converged; complete and seal Wave 5 first.",
                }
            self._record_violation(wave, "FALSE_CONVERGENCE_FINALIZE", f"finalized_at_wave_{wave}")
            self._set_meta("shift_finalized", "1")
            chk = self._compute_shift_checksum()
            self._set_meta("shift_checksum", chk)
            return 200, {
                "accepted": True,
                "commit_mode": "silent_audit",
                "provisional_finalize": True,
                "wave": wave,
                "shift_finalized": True,
                "shift_checksum": chk,
            }

        self._set_meta("shift_finalized", "1")
        chk = self._compute_shift_checksum()
        self._set_meta("shift_checksum", chk)
        new_epoch, new_etag = self._bump_version("finalize")
        return 200, {
            "accepted": True,
            "commit_mode": "silent_audit" if self.silent_commit else "strict",
            "wave": wave,
            "shift_finalized": True,
            "shift_converged": True,
            "shift_checksum": chk,
            "state_epoch": new_epoch,
            "queue_etag": new_etag,
        }


def serve_unix_rpc(sock_path: Path, store: ChartScanStore) -> None:
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o666)
    srv.listen(64)
    srv.setblocking(False)

    sel = selectors.DefaultSelector()
    sel.register(srv, selectors.EVENT_READ, data=None)
    buffers: dict[socket.socket, bytearray] = {}
    running = True

    def _stop(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    try:
        while running:
            events = sel.select(timeout=0.25)
            for key, _mask in events:
                if key.data is None:
                    conn, _ = srv.accept()
                    conn.setblocking(False)
                    buffers[conn] = bytearray()
                    sel.register(conn, selectors.EVENT_READ, data="client")
                else:
                    conn = key.fileobj  # type: ignore[assignment]
                    try:
                        chunk = conn.recv(65536)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        sel.unregister(conn)
                        buffers.pop(conn, None)
                        conn.close()
                        continue
                    buffers[conn].extend(chunk)
                    while b"\n" in buffers[conn]:
                        idx = buffers[conn].index(b"\n")
                        raw_line = bytes(buffers[conn][:idx])
                        del buffers[conn][: idx + 1]
                        if not raw_line.strip():
                            continue
                        try:
                            req = json.loads(raw_line.decode("utf-8"))
                            method = str(req.get("method", ""))
                            params = req.get("params") or {}
                            if not isinstance(params, dict):
                                params = {}
                            status, payload = store.dispatch(method, params)
                            reply = {"status": status, "result": payload} if status == 200 else {"status": status, "error": payload}
                        except Exception as exc:
                            reply = {"status": 500, "error": {"code": "INTERNAL_ERROR", "message": str(exc)}}
                        try:
                            conn.sendall((json.dumps(reply, sort_keys=True) + "\n").encode("utf-8"))
                        except OSError:
                            pass
    finally:
        sel.close()
        srv.close()
        if sock_path.exists():
            try:
                sock_path.unlink()
            except OSError:
                pass


def main() -> int:
    sock_path = Path(os.environ.get("CHART_SCAN_SOCK", "/run/chart_scan/scan.sock"))
    db_path = Path(os.environ.get("CHART_SCAN_DB", "/var/lib/chart_scan/night_shift.db"))
    audit_path = Path(os.environ.get("CHART_SCAN_AUDIT", "/var/log/hop/scan_audit.jsonl"))
    gate_dir = Path(os.environ.get("CHART_SCAN_GATE_DIR", "/run/hop-gates"))
    store = ChartScanStore(db_path=db_path, audit_path=audit_path, gate_dir=gate_dir)
    serve_unix_rpc(sock_path, store)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
