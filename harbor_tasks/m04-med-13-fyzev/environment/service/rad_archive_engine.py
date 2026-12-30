"""NamedTuple records, SQLite registry, and stream archive engine for m04-med-13-fyzev."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, NamedTuple

import rad_seed

WINDOW_SLOTS: tuple[str, ...] = ("W1", "W2", "W3", "W4")


class SuiteEntry(NamedTuple):
    suite_id: str
    modality: str
    exam_count: int
    excess_dlp_events: int

    def as_dict(self) -> dict[str, Any]:
        return self._asdict()


class TelemetryFrame(NamedTuple):
    directive_type: str
    window: str
    seq: int
    suite_ref: str
    physicist_id: str
    note: str

    def as_dict(self) -> dict[str, Any]:
        return self._asdict()


class AuditRecord(NamedTuple):
    seq: int
    ts: float
    method: str
    path: str
    status: int
    req: dict[str, Any] | None


class RouteReply(NamedTuple):
    status: int
    payload: dict[str, Any]
    skip_audit: bool = False


class RadArchiveEngine:
    """Manages radiology dose SQLite tables, audit log stream, and RDSR telemetry synthesis."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._db_path = state_dir / "rad_registry.db"
        self._log_path = log_dir / "http_audit.jsonl"
        self._audit_seq = 0
        self._session_active = False
        self._staged_suites: tuple[str, ...] = ()
        self._staged_exams = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_sqlite()

    def _bootstrap_sqlite(self) -> None:
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rad_suites ("
                "suite_id TEXT PRIMARY KEY, modality TEXT NOT NULL, "
                "exam_count INTEGER NOT NULL, excess_dlp_events INTEGER NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rad_registry_seals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                "session_id TEXT NOT NULL, stage_ticket TEXT NOT NULL, "
                "active_suites_json TEXT NOT NULL, total_exams INTEGER NOT NULL, "
                "total_dose_risk_index INTEGER NOT NULL, registry_seal TEXT NOT NULL)"
            )
            conn.execute("DELETE FROM rad_suites")
            seed_rows = [
                SuiteEntry(
                    d["suite_id"],
                    d["modality"],
                    d["exam_count"],
                    d["excess_dlp_events"],
                )
                for d in rad_seed.SUITES
            ]
            conn.executemany(
                "INSERT INTO rad_suites(suite_id, modality, exam_count, excess_dlp_events) "
                "VALUES (?, ?, ?, ?)",
                seed_rows,
            )
            conn.commit()
        finally:
            conn.close()

    def record_audit(
        self,
        method: str,
        path: str,
        status: int,
        req_body: dict[str, Any] | None,
    ) -> None:
        self._audit_seq += 1
        rec = AuditRecord(
            seq=self._audit_seq,
            ts=round(time.time(), 3),
            method=method,
            path=path,
            status=status,
            req=req_body,
        )
        with self._log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec._asdict()) + "\n")

    def open_dose_session(self) -> str:
        self._session_active = True
        return rad_seed.SESSION_ID

    def fetch_all_suites(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(self._db_path)
        try:
            rows = conn.execute(
                "SELECT suite_id, modality, exam_count, excess_dlp_events "
                "FROM rad_suites ORDER BY suite_id"
            ).fetchall()
        finally:
            conn.close()
        return [SuiteEntry(*row).as_dict() for row in rows]

    def stage_dose_summary(
        self,
        session_id: str,
        active_suites: list[str],
        total_exams: int,
    ) -> str | None:
        if not self._session_active or session_id != rad_seed.SESSION_ID:
            return None
        self._staged_suites = tuple(sorted(active_suites))
        self._staged_exams = int(total_exams)
        return rad_seed.STAGE_TICKET

    def commit_registry_seal(self, stage_ticket: str, total_dose_risk_index: int) -> bool:
        if stage_ticket != rad_seed.STAGE_TICKET or not self._staged_suites:
            return False
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO rad_registry_seals("
                "ts, session_id, stage_ticket, active_suites_json, "
                "total_exams, total_dose_risk_index, registry_seal"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    round(time.time(), 3),
                    rad_seed.SESSION_ID,
                    stage_ticket,
                    json.dumps(list(self._staged_suites)),
                    self._staged_exams,
                    int(total_dose_risk_index),
                    rad_seed.REGISTRY_SEAL,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return True

    @staticmethod
    def build_archive_window(window: str) -> list[dict[str, Any]]:
        frames = [
            TelemetryFrame(
                directive_type="DICOM_RDSR_TELEMETRY",
                window=window,
                seq=idx,
                suite_ref=f"RAD-0{(idx % 8) + 1}",
                physicist_id=f"MP-{(idx % 6) + 1:02d}",
                note=(
                    f"[{window} DICOM RDSR Verification #{idx:03d}] CTDIvol, DLP phantom baseline, and "
                    f"kVp/mAs exposure audit for acquisition batch #{(idx % 15) + 1} within ACR DRL tolerance; "
                    f"no phantom drift surge, exam backfill, calibration lockout, or artifact retraction."
                ),
            ).as_dict()
            for idx in range(1, 280)
        ]
        insert_pos = 117 + WINDOW_SLOTS.index(window) * 14
        frames.insert(insert_pos, rad_seed.WINDOW_DIRECTIVES[window])
        return frames
