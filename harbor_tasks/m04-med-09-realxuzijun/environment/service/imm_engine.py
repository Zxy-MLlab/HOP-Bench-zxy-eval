"""NamedTuple immunogenicity cohort engine, SQLite ledger, and stream generator (m04-med-09-realxuzijun)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, NamedTuple

import imm_seed


class TrialArmRecord(NamedTuple):
    arm_id: str
    adjuvant: str
    evaluable_n: int
    mean_gmt: int


class AssayReadoutRecord(NamedTuple):
    event_class: str
    interval: str
    seq: int
    arm_ref: str
    plate_id: str
    detail: str


class AuditLogRecord(NamedTuple):
    seq: int
    ts: float
    method: str
    path: str
    status: int
    req: Any


class SignoffReceipt(NamedTuple):
    ts: float
    evaluable_arms_json: str
    total_immunogenicity_score: int
    lock_token: str
    seal: str


class ImmunogenicityEngine:
    """Manages SQLite trial-arm cohort state, DSMB signoffs, audit log, and ELISA plate streams."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_file = state_dir / "imm_cohort.db"
        self._audit_file = log_dir / "imm_http_audit.jsonl"
        self._audit_seq = 0
        self._setup_schema()

    def _setup_schema(self) -> None:
        con = sqlite3.connect(self._db_file)
        try:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS trial_arms (
                    arm_id TEXT PRIMARY KEY,
                    adjuvant TEXT NOT NULL,
                    evaluable_n INTEGER NOT NULL,
                    mean_gmt INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dsmb_signoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    evaluable_arms_json TEXT NOT NULL,
                    total_immunogenicity_score INTEGER NOT NULL,
                    lock_token TEXT NOT NULL,
                    seal TEXT NOT NULL
                );
                DELETE FROM trial_arms;
                """
            )
            con.executemany(
                "INSERT INTO trial_arms(arm_id, adjuvant, evaluable_n, mean_gmt) VALUES (?, ?, ?, ?)",
                imm_seed.ARM_TUPLES,
            )
            con.commit()
        finally:
            con.close()

    def query_arms(self) -> list[dict[str, Any]]:
        con = sqlite3.connect(self._db_file)
        try:
            fetched = con.execute(
                "SELECT arm_id, adjuvant, evaluable_n, mean_gmt FROM trial_arms ORDER BY arm_id"
            ).fetchall()
        finally:
            con.close()
        return [TrialArmRecord(*row)._asdict() for row in fetched]

    def build_interval_records(self, interval: str) -> list[dict[str, Any]] | None:
        if interval not in imm_seed.INTERVALS:
            return None
        slot_index = imm_seed.INTERVALS.index(interval)
        rows = [
            AssayReadoutRecord(
                event_class="ELISA_PLATE_READOUT",
                interval=interval,
                seq=idx,
                arm_ref=f"ARM-{(idx % 8) + 1:02d}",
                plate_id=f"ELISA-P{(idx % 12) + 1:02d}",
                detail=(
                    f"[{interval} Assay Plate #{idx:03d}] Duplicate neutralizing antibody optical density "
                    f"validated on central serology analyzer #{(idx % 5) + 1}; CV below 8 percent QC cap; "
                    f"no assay retest adjustment, protocol deviation exclusion, or futility halt recorded."
                ),
            )._asdict()
            for idx in range(1, 265)
        ]
        rows.insert(118 + slot_index * 10, dict(imm_seed.DIRECTIVES[interval]))
        return rows

    def persist_signoff(self, evaluable_arms: list[str], total_score: int, lock_token: str) -> SignoffReceipt:
        receipt = SignoffReceipt(
            ts=round(time.time(), 3),
            evaluable_arms_json=json.dumps(sorted(evaluable_arms)),
            total_immunogenicity_score=int(total_score),
            lock_token=lock_token,
            seal=imm_seed.SEAL,
        )
        con = sqlite3.connect(self._db_file)
        try:
            con.execute(
                "INSERT INTO dsmb_signoffs("
                "ts, evaluable_arms_json, total_immunogenicity_score, lock_token, seal"
                ") VALUES (?, ?, ?, ?, ?)",
                receipt,
            )
            con.commit()
        finally:
            con.close()
        return receipt

    def record_audit(self, method: str, path: str, status: int, req_body: Any = None) -> None:
        self._audit_seq += 1
        entry = AuditLogRecord(
            seq=self._audit_seq,
            ts=round(time.time(), 3),
            method=method,
            path=path,
            status=status,
            req=req_body,
        )
        with self._audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry._asdict()) + "\n")
