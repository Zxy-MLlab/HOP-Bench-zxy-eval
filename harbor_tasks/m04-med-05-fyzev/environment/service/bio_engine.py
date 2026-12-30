"""Biobank domain models, cryo state enum, storage and telemetry synthesis (m04-med-05-fyzev)."""
from __future__ import annotations

import dataclasses
import enum
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import bio_seed


class CryoState(enum.Enum):
    NOMINAL = "NOMINAL"
    EXCURSION_ALERT = "EXCURSION_ALERT"
    CONDEMNED = "CONDEMNED"
    CERTIFIED = "CERTIFIED"


class ObservationWindow(enum.Enum):
    W1 = 0
    W2 = 1
    W3 = 2
    W4 = 3

    @classmethod
    def ordered_names(cls) -> list[str]:
        return [member.name for member in cls]

    @classmethod
    def resolve(cls, raw: str) -> ObservationWindow | None:
        return cls.__members__.get(raw.upper())


@dataclasses.dataclass(frozen=True)
class FreezerSpecimenRecord:
    freezer_id: str
    specimen_type: str
    stored_aliquots: int
    excursion_minutes: int
    state: CryoState = CryoState.NOMINAL

    def to_payload(self) -> dict[str, Any]:
        return {
            "freezer_id": self.freezer_id,
            "specimen_type": self.specimen_type,
            "stored_aliquots": self.stored_aliquots,
            "excursion_minutes": self.excursion_minutes,
        }


@dataclasses.dataclass(frozen=True)
class ProbeTelemetrySample:
    window: str
    seq: int
    freezer_ref: str
    manifold: str
    detail: str
    record_type: str = "CRYO_PROBE_SAMPLE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_type": self.record_type,
            "window": self.window,
            "seq": self.seq,
            "freezer_ref": self.freezer_ref,
            "manifold": self.manifold,
            "detail": self.detail,
        }


@dataclasses.dataclass(frozen=True)
class CertificationSnapshot:
    viable_freezers: tuple[str, ...]
    total_degradation_index: int
    seal: str
    state: CryoState = CryoState.CERTIFIED


class BiobankEngine:
    """Encapsulates cold-chain catalog, SQLite certification log, and audit trail."""

    _SCHEMA_SQL = (
        "CREATE TABLE IF NOT EXISTS bio_certifications ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "ts REAL NOT NULL, "
        "viable_freezers_json TEXT NOT NULL, "
        "total_degradation_index INTEGER NOT NULL, "
        "seal TEXT NOT NULL)"
    )

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._db_file = state_dir / "bio_state.db"
        self._audit_path = log_dir / "bio_audit.jsonl"
        self._mutex = threading.RLock()
        self._counter = 0
        self._bundle = bio_seed.load_biobank_bundle()
        self._catalog = self._materialize_catalog()
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_database()

    def _materialize_catalog(self) -> list[FreezerSpecimenRecord]:
        threshold = int(self._bundle["policy"]["critical_excursion_min"])
        units: list[FreezerSpecimenRecord] = []
        for row in self._bundle["freezers"]:
            mins = int(row["excursion_minutes"])
            st = CryoState.EXCURSION_ALERT if mins >= threshold else CryoState.NOMINAL
            units.append(
                FreezerSpecimenRecord(
                    freezer_id=row["freezer_id"],
                    specimen_type=row["specimen_type"],
                    stored_aliquots=int(row["stored_aliquots"]),
                    excursion_minutes=mins,
                    state=st,
                )
            )
        return units

    def _bootstrap_database(self) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.execute(self._SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    def list_freezers_view(self) -> dict[str, Any]:
        return {
            "windows": ObservationWindow.ordered_names(),
            "freezers": [unit.to_payload() for unit in self._catalog],
        }

    def stability_view(self) -> dict[str, Any]:
        return {"risk_unit_per_min": dict(self._bundle["stability"])}

    def policy_view(self) -> dict[str, Any]:
        return dict(self._bundle["policy"])

    def synthesize_window(self, win: ObservationWindow) -> dict[str, Any]:
        label = win.name
        stream: list[dict[str, Any]] = []
        for seq_no in range(1, 265):
            sample = ProbeTelemetrySample(
                window=label,
                seq=seq_no,
                freezer_ref=f"CRYO-A{(seq_no % 8) + 1}",
                manifold=f"LN2-MANIFOLD-{(seq_no % 4) + 1}",
                detail=(
                    f"[{label} Probe Telemetry #{seq_no:03d}] Vapor-phase thermocouple reading steady at -186.4C "
                    f"across storage rack bay #{(seq_no % 9) + 1}; lid interlock closed and pressure nominal; "
                    f"no valve drift, aliquot transfer, sensor recalibration, or unit condemnation logged."
                ),
            )
            stream.append(sample.to_dict())
        splice_pos = 112 + win.value * 12
        directive = dict(self._bundle["directives"][label])
        stream.insert(splice_pos, directive)
        return {"window": label, "records": stream}

    def commit_certification(self, viable_freezers: list[str], total_index: int) -> CertificationSnapshot:
        snap = CertificationSnapshot(
            viable_freezers=tuple(sorted(viable_freezers)),
            total_degradation_index=int(total_index),
            seal=str(self._bundle["seal"]),
        )
        with self._mutex:
            conn = sqlite3.connect(self._db_file)
            try:
                conn.execute(
                    "INSERT INTO bio_certifications("
                    "ts, viable_freezers_json, total_degradation_index, seal"
                    ") VALUES (?, ?, ?, ?)",
                    (
                        round(time.time(), 3),
                        json.dumps(list(snap.viable_freezers)),
                        snap.total_degradation_index,
                        snap.seal,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return snap

    def append_audit(self, method: str, path: str, status: int, req_payload: Any = None) -> None:
        with self._mutex:
            self._counter += 1
            entry = {
                "seq": self._counter,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_payload,
            }
            with self._audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
