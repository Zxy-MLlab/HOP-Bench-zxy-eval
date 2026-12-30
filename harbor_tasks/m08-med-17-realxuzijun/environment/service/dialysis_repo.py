"""Dataclass-backed SQLite repository for Dialysis Unit 3-Shift Roster (m08-med-17-realxuzijun)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from dialysis_chairs import GENESIS_DIGEST, OPENING_CHAIRS, SHIFT_ORDER


@dataclass(frozen=True)
class ChairMetrics:
    cum_uf_removed_ml: int
    cum_saline_bolus_ml: int
    net_fluid_removed_ml: int
    min_sbp_mmhg: int
    chair_status: str

    @classmethod
    def coerce(cls, raw: dict) -> ChairMetrics:
        return cls(
            cum_uf_removed_ml=int(raw["cum_uf_removed_ml"]),
            cum_saline_bolus_ml=int(raw["cum_saline_bolus_ml"]),
            net_fluid_removed_ml=int(raw["net_fluid_removed_ml"]),
            min_sbp_mmhg=int(raw["min_sbp_mmhg"]),
            chair_status=str(raw["chair_status"]),
        )

    def as_dict(self) -> dict:
        return {
            "cum_uf_removed_ml": self.cum_uf_removed_ml,
            "cum_saline_bolus_ml": self.cum_saline_bolus_ml,
            "net_fluid_removed_ml": self.net_fluid_removed_ml,
            "min_sbp_mmhg": self.min_sbp_mmhg,
            "chair_status": self.chair_status,
        }


@dataclass(frozen=True)
class ShiftCheckpoint:
    shift: str
    parent_digest: str
    handoff_digest: str
    chairs: dict[str, dict]

    def to_payload(self) -> dict:
        return {
            "shift": self.shift,
            "parent_digest": self.parent_digest,
            "handoff_digest": self.handoff_digest,
            "chairs": self.chairs,
        }


@dataclass(frozen=True)
class RosterSummary:
    opening_locked: bool
    archived: bool
    wipe_count: int
    committed_shifts: list[str]

    def to_payload(self) -> dict:
        return {
            "opening_locked": self.opening_locked,
            "archived": self.archived,
            "wipe_count": self.wipe_count,
            "committed_shifts": self.committed_shifts,
        }


@dataclass(frozen=True)
class HandoffReceipt:
    shift: str
    parent_digest: str
    handoff_digest: str
    wiped_entries: int

    def to_payload(self) -> dict:
        return {
            "shift": self.shift,
            "parent_digest": self.parent_digest,
            "handoff_digest": self.handoff_digest,
            "opening_locked": True,
            "workspace_work_wiped": True,
            "wiped_entries": self.wiped_entries,
        }


@dataclass(frozen=True)
class LedgerReply:
    code: int
    body: dict
    audit_detail: dict = field(default_factory=dict)
    should_audit: bool = True


def compute_shift_digest(shift: str, parent_digest: str, chairs: dict[str, dict]) -> str:
    envelope = {"shift": shift, "parent_digest": parent_digest, "chairs": chairs}
    blob = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:24]


class DialysisLedgerRepo:
    """Thread-safe SQLite + JSONL audit store for dialysis shift checkpoints."""

    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self._db_path = db_path
        self._workspace = workspace
        self._audit_path = log_dir / "audit.jsonl"
        self._lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_tables()
        self._event_seq = self._count_existing_events()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path))

    def _ensure_tables(self) -> None:
        schema = (
            "CREATE TABLE IF NOT EXISTS dialysis_meta ("
            "k TEXT PRIMARY KEY, v TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS shift_checkpoints ("
            "shift TEXT PRIMARY KEY, parent_digest TEXT NOT NULL, "
            "handoff_digest TEXT NOT NULL, chairs_json TEXT NOT NULL, "
            "committed_at REAL NOT NULL)",
        )
        seeds = (("opening_locked", "0"), ("archived", "0"), ("wipe_count", "0"))
        with self._connect() as conn:
            for ddl in schema:
                conn.execute(ddl)
            conn.executemany("INSERT OR IGNORE INTO dialysis_meta (k, v) VALUES (?, ?)", seeds)
            conn.commit()

    def _count_existing_events(self) -> int:
        if not self._audit_path.is_file():
            return 0
        raw_lines = self._audit_path.read_text(encoding="utf-8").splitlines()
        return sum(1 for ln in raw_lines if ln.strip())

    def record_audit(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        with self._lock:
            self._event_seq += 1
            row = {
                "seq": self._event_seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "detail": detail or {},
            }
            with self._audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")

    def _fetch_flag(self, conn: sqlite3.Connection, name: str) -> str:
        found = conn.execute("SELECT v FROM dialysis_meta WHERE k = ?", (name,)).fetchone()
        return found[0] if found else ""

    def _upsert_flag(self, conn: sqlite3.Connection, name: str, val: str) -> None:
        conn.execute(
            "INSERT INTO dialysis_meta (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (name, val),
        )

    def _load_all_checkpoints(self, conn: sqlite3.Connection) -> dict[str, ShiftCheckpoint]:
        query = "SELECT shift, parent_digest, handoff_digest, chairs_json FROM shift_checkpoints"
        result: dict[str, ShiftCheckpoint] = {}
        for shift, parent_dg, handoff_dg, raw_chairs in conn.execute(query):
            result[shift] = ShiftCheckpoint(
                shift=shift,
                parent_digest=parent_dg,
                handoff_digest=handoff_dg,
                chairs=json.loads(raw_chairs),
            )
        return result

    def _purge_work_dir(self) -> int:
        target = self._workspace / "work"
        target.mkdir(parents=True, exist_ok=True)
        count = 0
        for item in list(target.iterdir()):
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()
            count += 1
        return count

    def read_status(self) -> RosterSummary:
        with self._lock, self._connect() as conn:
            cps = self._load_all_checkpoints(conn)
            return RosterSummary(
                opening_locked=self._fetch_flag(conn, "opening_locked") == "1",
                archived=self._fetch_flag(conn, "archived") == "1",
                wipe_count=int(self._fetch_flag(conn, "wipe_count") or "0"),
                committed_shifts=[s for s in SHIFT_ORDER if s in cps],
            )

    def is_opening_locked(self) -> bool:
        with self._lock, self._connect() as conn:
            return self._fetch_flag(conn, "opening_locked") == "1"

    def find_checkpoint(self, shift: str) -> ShiftCheckpoint | None:
        with self._lock, self._connect() as conn:
            return self._load_all_checkpoints(conn).get(shift)

    def commit_handoff(
        self,
        shift: str | None,
        parent_digest: str | None,
        chairs_raw: object,
    ) -> LedgerReply:
        if shift not in SHIFT_ORDER:
            return LedgerReply(400, {"error": "invalid_shift"}, {"shift": shift})

        with self._lock, self._connect() as conn:
            cps = self._load_all_checkpoints(conn)
            if shift in cps:
                return LedgerReply(
                    409,
                    {"error": f"shift_already_committed:{shift}"},
                    {"shift": shift},
                )

            next_slot = len(cps)
            expected_shift = SHIFT_ORDER[next_slot]
            if expected_shift != shift:
                return LedgerReply(
                    409,
                    {"error": "out_of_order_shift", "expected_shift": expected_shift},
                    {"shift": shift, "expected_shift": expected_shift},
                )

            expected_parent = (
                GENESIS_DIGEST
                if next_slot == 0
                else cps[SHIFT_ORDER[next_slot - 1]].handoff_digest
            )
            if parent_digest != expected_parent:
                return LedgerReply(
                    409,
                    {"error": "parent_digest_mismatch"},
                    {"shift": shift, "reason": "parent_digest_mismatch"},
                )

            if not isinstance(chairs_raw, dict) or set(chairs_raw) != set(OPENING_CHAIRS):
                return LedgerReply(400, {"error": "chairs_incomplete"}, {"shift": shift})

            clean_chairs: dict[str, dict] = {}
            for cid in sorted(OPENING_CHAIRS):
                entry = chairs_raw[cid]
                if not isinstance(entry, dict):
                    return LedgerReply(400, {"error": f"invalid_entry:{cid}"}, {"shift": shift})
                try:
                    clean_chairs[cid] = ChairMetrics.coerce(entry).as_dict()
                except (KeyError, TypeError, ValueError):
                    return LedgerReply(400, {"error": f"malformed_fields:{cid}"}, {"shift": shift})

            digest = compute_shift_digest(shift, parent_digest, clean_chairs)
            conn.execute(
                "INSERT INTO shift_checkpoints "
                "(shift, parent_digest, handoff_digest, chairs_json, committed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (shift, parent_digest, digest, json.dumps(clean_chairs, sort_keys=True), time.time()),
            )
            self._upsert_flag(conn, "opening_locked", "1")
            new_wipes = int(self._fetch_flag(conn, "wipe_count") or "0") + 1
            self._upsert_flag(conn, "wipe_count", str(new_wipes))
            conn.commit()
            removed = self._purge_work_dir()

        receipt = HandoffReceipt(
            shift=shift,
            parent_digest=parent_digest,
            handoff_digest=digest,
            wiped_entries=removed,
        )
        return LedgerReply(
            200,
            receipt.to_payload(),
            {"shift": shift, "handoff_digest": digest, "wiped_entries": removed},
        )

    def archive_day(self, final_handoff_digest: str | None) -> LedgerReply:
        with self._lock, self._connect() as conn:
            cps = self._load_all_checkpoints(conn)
            if "NOCTURNAL" not in cps:
                return LedgerReply(409, {"error": "nocturnal_handoff_required"})
            if self._fetch_flag(conn, "archived") == "1":
                return LedgerReply(409, {"error": "already_archived"})
            if final_handoff_digest != cps["NOCTURNAL"].handoff_digest:
                return LedgerReply(409, {"error": "final_digest_mismatch"})

            self._upsert_flag(conn, "archived", "1")
            conn.commit()
            chain = {s: cps[s].handoff_digest for s in SHIFT_ORDER}

        return LedgerReply(
            200,
            {"archived": True, "shift_digests": chain},
            {"final_handoff_digest": final_handoff_digest},
        )
