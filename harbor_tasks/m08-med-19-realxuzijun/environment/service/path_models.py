"""Dataclasses and persistence helpers for Surgical Pathology Cold-Chain (m08-med-19-realxuzijun)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from path_cassettes import GENESIS_DIGEST, OPENING_CASSETTES, STATION_ORDER


@dataclass(frozen=True)
class CassetteReading:
    cold_ischemia_min: int
    formalin_fix_hr: float
    chamber_temp_c: float
    excursion_events: int
    integrity_status: str

    @classmethod
    def parse(cls, raw: dict) -> CassetteReading:
        return cls(
            cold_ischemia_min=int(raw["cold_ischemia_min"]),
            formalin_fix_hr=round(float(raw["formalin_fix_hr"]), 1),
            chamber_temp_c=round(float(raw["chamber_temp_c"]), 1),
            excursion_events=int(raw["excursion_events"]),
            integrity_status=str(raw["integrity_status"]),
        )

    def serialize(self) -> dict:
        return {
            "cold_ischemia_min": self.cold_ischemia_min,
            "formalin_fix_hr": self.formalin_fix_hr,
            "chamber_temp_c": self.chamber_temp_c,
            "excursion_events": self.excursion_events,
            "integrity_status": self.integrity_status,
        }


@dataclass(frozen=True)
class StationCustody:
    station: str
    parent_digest: str
    transfer_digest: str
    cassettes: dict[str, dict]

    def serialize(self) -> dict:
        return {
            "station": self.station,
            "parent_digest": self.parent_digest,
            "transfer_digest": self.transfer_digest,
            "cassettes": self.cassettes,
        }


@dataclass(frozen=True)
class RawHttpRequest:
    method: str
    raw_target: str
    path: str
    headers: dict[str, str]
    body_bytes: bytes


@dataclass(frozen=True)
class RawHttpResponse:
    status: int
    payload: dict
    audit_detail: dict = field(default_factory=dict)
    log_enabled: bool = True


def digest_transfer(station: str, parent_digest: str, cassettes: dict[str, dict]) -> str:
    canonical = {
        "station": station,
        "parent_digest": parent_digest,
        "cassettes": cassettes,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class ColdChainStore:
    """SQLite state + JSONL audit trail for pathology cold-chain stations."""

    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self.db_path = db_path
        self.workspace = workspace
        self.audit_file = log_dir / "audit.jsonl"
        log_dir.mkdir(parents=True, exist_ok=True)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_storage()
        self._seq = self._existing_audit_count()

    def _init_storage(self) -> None:
        with sqlite3.connect(str(self.db_path)) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS coldchain_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS station_transfers (
                    station TEXT PRIMARY KEY,
                    parent_digest TEXT NOT NULL,
                    transfer_digest TEXT NOT NULL,
                    cassettes_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                );
                """
            )
            db.executemany(
                "INSERT OR IGNORE INTO coldchain_meta (k, v) VALUES (?, ?)",
                [("opening_locked", "0"), ("signed_out", "0"), ("wipe_count", "0")],
            )
            db.commit()

    def _existing_audit_count(self) -> int:
        if not self.audit_file.exists():
            return 0
        return sum(1 for ln in self.audit_file.read_text(encoding="utf-8").splitlines() if ln.strip())

    def append_audit(self, method: str, path: str, status: int, detail: dict) -> None:
        self._seq += 1
        record = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail,
        }
        with self.audit_file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(record, separators=(",", ":")) + "\n")

    def open_db(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def read_meta(self, db: sqlite3.Connection, key: str) -> str:
        row = db.execute("SELECT v FROM coldchain_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def write_meta(self, db: sqlite3.Connection, key: str, value: str) -> None:
        db.execute(
            "INSERT INTO coldchain_meta (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    def all_transfers(self, db: sqlite3.Connection) -> dict[str, StationCustody]:
        rows = db.execute(
            "SELECT station, parent_digest, transfer_digest, cassettes_json FROM station_transfers"
        ).fetchall()
        return {
            st: StationCustody(
                station=st,
                parent_digest=pd,
                transfer_digest=td,
                cassettes=json.loads(cj),
            )
            for st, pd, td, cj in rows
        }

    def clear_work_scratch(self) -> int:
        work_root = self.workspace / "work"
        work_root.mkdir(parents=True, exist_ok=True)
        wiped = 0
        for child in list(work_root.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
            wiped += 1
        return wiped

    def validate_cassettes(self, station: str, raw_map: object) -> tuple[dict[str, dict] | None, RawHttpResponse | None]:
        if not isinstance(raw_map, dict) or set(raw_map.keys()) != set(OPENING_CASSETTES.keys()):
            return None, RawHttpResponse(400, {"error": "cassettes_incomplete"}, {"station": station})
        clean: dict[str, dict] = {}
        for cid in sorted(OPENING_CASSETTES.keys()):
            item = raw_map[cid]
            if not isinstance(item, dict):
                return None, RawHttpResponse(400, {"error": f"invalid_entry:{cid}"}, {"station": station})
            try:
                clean[cid] = CassetteReading.parse(item).serialize()
            except (KeyError, TypeError, ValueError):
                return None, RawHttpResponse(400, {"error": f"malformed_fields:{cid}"}, {"station": station})
        return clean, None

    def expected_parent_for(self, transfers: dict[str, StationCustody], index: int) -> str:
        if index == 0:
            return GENESIS_DIGEST
        return transfers[STATION_ORDER[index - 1]].transfer_digest
