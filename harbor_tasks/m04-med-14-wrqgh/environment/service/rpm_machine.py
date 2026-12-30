"""Finite-state machine RpmCycleMachine for Telehealth RPM escalation audit (m04-med-14-wrqgh)."""
from __future__ import annotations

import enum
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import rpm_seed


class AuditPhase(enum.Enum):
    IDLE = "IDLE"
    AUDIT_OPEN = "AUDIT_OPEN"
    ESCALATIONS_STAGED = "ESCALATIONS_STAGED"
    FINALIZED = "FINALIZED"


class RpmCycleMachine:
    """Explicit state machine coordinating RPM audit lifecycle, SQLite storage, and cycle streams."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = state_dir / "rpm_audit.db"
        self._log_path = log_dir / "cli_audit.jsonl"
        self._lock = threading.RLock()
        self._phase = AuditPhase.IDLE
        self._staged_cohorts: list[str] = []
        self._staged_patients: int = -1
        self._audit_counter = 0
        self._initialize_schema()

    @property
    def phase(self) -> AuditPhase:
        return self._phase

    def _initialize_schema(self) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rpm_cohorts (
                    cohort_id TEXT PRIMARY KEY,
                    pathway TEXT NOT NULL,
                    enrolled_patients INTEGER NOT NULL,
                    red_alerts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rpm_attestations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    audit_id TEXT NOT NULL,
                    stage_ref TEXT NOT NULL,
                    active_cohorts_json TEXT NOT NULL,
                    total_enrolled_patients INTEGER NOT NULL,
                    total_net_escalation_usd INTEGER NOT NULL,
                    attestation_code TEXT NOT NULL
                );
                DELETE FROM rpm_cohorts;
                """
            )
            conn.executemany(
                "INSERT INTO rpm_cohorts(cohort_id, pathway, enrolled_patients, red_alerts) VALUES (?, ?, ?, ?)",
                [
                    (c["cohort_id"], c["pathway"], c["enrolled_patients"], c["red_alerts"])
                    for c in rpm_seed.COHORTS
                ],
            )
            conn.commit()
        finally:
            conn.close()

    def transition_open_audit(self) -> str:
        with self._lock:
            self._phase = AuditPhase.AUDIT_OPEN
            return rpm_seed.AUDIT_ID

    def transition_stage_escalations(
        self,
        audit_id: str,
        active_cohorts: list[str],
        total_patients: int,
    ) -> str | None:
        with self._lock:
            allowed = {AuditPhase.AUDIT_OPEN, AuditPhase.ESCALATIONS_STAGED, AuditPhase.FINALIZED}
            if self._phase not in allowed or audit_id != rpm_seed.AUDIT_ID:
                return None
            self._staged_cohorts = sorted(active_cohorts)
            self._staged_patients = int(total_patients)
            self._phase = AuditPhase.ESCALATIONS_STAGED
            return rpm_seed.STAGE_REF

    def transition_finalize_audit(self, stage_ref: str, total_net_usd: int) -> str | None:
        with self._lock:
            allowed = {AuditPhase.ESCALATIONS_STAGED, AuditPhase.FINALIZED}
            if self._phase not in allowed or stage_ref != rpm_seed.STAGE_REF or not self._staged_cohorts:
                return None
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    "INSERT INTO rpm_attestations("
                    "ts, audit_id, stage_ref, active_cohorts_json, "
                    "total_enrolled_patients, total_net_escalation_usd, attestation_code"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        round(time.time(), 3),
                        rpm_seed.AUDIT_ID,
                        stage_ref,
                        json.dumps(self._staged_cohorts),
                        self._staged_patients,
                        int(total_net_usd),
                        rpm_seed.ATTESTATION_CODE,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            self._phase = AuditPhase.FINALIZED
            return rpm_seed.ATTESTATION_CODE

    def fetch_cohorts(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(self._db_path)
        try:
            rows = conn.execute(
                "SELECT cohort_id, pathway, enrolled_patients, red_alerts "
                "FROM rpm_cohorts ORDER BY cohort_id"
            ).fetchall()
        finally:
            conn.close()
        keys = ("cohort_id", "pathway", "enrolled_patients", "red_alerts")
        return [dict(zip(keys, row)) for row in rows]

    def emit_cycle_packets(self, cycle_code: str) -> list[dict[str, Any]] | None:
        if cycle_code not in rpm_seed.CYCLES:
            return None
        slot = rpm_seed.CYCLES.index(cycle_code)
        packets: list[dict[str, Any]] = []
        seq = 1
        while seq < 280:
            packets.append(
                {
                    "event_class": "CELLULAR_VITALS_HEARTBEAT",
                    "cycle": cycle_code,
                    "seq": seq,
                    "cohort_ref": f"RPM-0{(seq % 8) + 1}",
                    "nurse_pod": f"TELE-RN-{(seq % 5) + 1}",
                    "note": (
                        f"[{cycle_code} RPM Telemetry Packet #{seq:03d}] Home cuff BP, pulse-oximetry SpO2, and "
                        f"CGM interstitial trend window #{(seq % 12) + 1} nominal within chronic-care baseline; "
                        f"no cluster spike, enrollment sync addition, gateway outage pause, or artifact dismissal."
                    ),
                }
            )
            seq += 1
        packets.insert(121 + slot * 15, dict(rpm_seed.CYCLE_DIRECTIVES[cycle_code]))
        return packets

    def record_cli_event(self, method: str, path: str, status: int, req_body: Any = None) -> None:
        with self._lock:
            self._audit_counter += 1
            entry = {
                "seq": self._audit_counter,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
            }
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
