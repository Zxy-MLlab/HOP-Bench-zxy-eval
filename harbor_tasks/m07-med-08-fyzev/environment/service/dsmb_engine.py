"""Domain models, state enums, and SQLite reconciliation engine for m07-med-08-fyzev."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Iterator

TASK_IDENTIFIER = "m07-med-08-fyzev"
DELAYED_MEDDRA_TERM = "Neutropenia"


class SiteReconcileStatus(str, Enum):
    RECONCILED = "RECONCILED"
    DELAYED_SITE_UPDATE = "DELAYED_SITE_UPDATE"


class QueueStage(str, Enum):
    AWAITING_SUBMISSION = "AWAITING_SUBMISSION"
    STAGED_FOR_DSMB_READBACK = "STAGED_FOR_DSMB_READBACK"


class HoldReason(str, Enum):
    MISSING_PI_SIGNOFF = "MISSING_PI_SIGNOFF"
    UNCODED_MEDDRA_SAE = "UNCODED_MEDDRA_SAE"
    EDC_SAFETY_MISMATCH = "EDC_SAFETY_MISMATCH"


class AuditNote(str, Enum):
    NONE = ""
    READBACK_CLEAN = "DSMB_READBACK_CLEAN"
    READBACK_DELAYED = "DSMB_DELAYED_UPDATE"
    LOCK_VERIFIED = "LOCK_VERIFIED"
    LOCK_WITHOUT_READBACK = "LOCK_WITHOUT_READBACK"


@dataclass(frozen=True)
class SiteProfile:
    site_id: str
    center: str
    enrolled: int
    pi_signed_off: bool
    edc_sae_count: int
    uncoded_sae_count: int
    safety_db_sae_count: int

    def public_summary(self) -> dict[str, Any]:
        return {
            "site_id": self.site_id,
            "center": self.center,
            "enrolled": self.enrolled,
            "pi_signed_off": self.pi_signed_off,
        }

    def edc_entry(self) -> dict[str, int]:
        return {
            "edc_sae_count": self.edc_sae_count,
            "uncoded_sae_count": self.uncoded_sae_count,
        }

    def safety_entry(self) -> dict[str, int]:
        return {"safety_db_sae_count": self.safety_db_sae_count}


@dataclass(frozen=True)
class DelayedEventSpec:
    site_id: str
    live_safety_count: int
    delayed_sae_id: str
    meddra_pt: str = DELAYED_MEDDRA_TERM


@dataclass(frozen=True)
class CriteriaSpec:
    require_pi_signoff: bool
    max_uncoded_saes: int
    require_edc_safety_parity: bool
    hold_priority: tuple[HoldReason, ...]

    def to_payload(self) -> dict[str, Any]:
        return {
            "require_pi_signoff": self.require_pi_signoff,
            "max_uncoded_saes": self.max_uncoded_saes,
            "require_edc_safety_parity": self.require_edc_safety_parity,
            "hold_priority": [reason.value for reason in self.hold_priority],
        }


@dataclass(frozen=True)
class ReconciliationRow:
    site_id: str
    submitted_sae_count: int
    live_safety_sae_count: int
    amended: bool
    delayed_sae_id: str

    @property
    def is_matched(self) -> bool:
        return self.submitted_sae_count == self.live_safety_sae_count

    def to_readback_dict(self, delayed_spec: DelayedEventSpec) -> dict[str, Any]:
        status = (
            SiteReconcileStatus.RECONCILED
            if self.is_matched
            else SiteReconcileStatus.DELAYED_SITE_UPDATE
        )
        entry: dict[str, Any] = {
            "site_id": self.site_id,
            "submitted_sae_count": self.submitted_sae_count,
            "live_safety_sae_count": self.live_safety_sae_count,
            "status": status.value,
            "amended": self.amended,
        }
        if not self.is_matched:
            entry["delayed_sae_id"] = delayed_spec.delayed_sae_id
            entry["meddra_pt"] = delayed_spec.meddra_pt
        elif self.delayed_sae_id:
            entry["delayed_sae_id"] = self.delayed_sae_id
        return entry


@dataclass(frozen=True)
class ServiceReply:
    status_code: int
    payload: dict[str, Any]
    req_body: Any = None
    note: AuditNote = AuditNote.NONE
    audit: bool = True


@dataclass(frozen=True)
class AuditEntry:
    seq: int
    method: str
    path: str
    status: int
    req: Any
    resp: dict[str, Any]
    note: str


TRIAL_PROFILES: tuple[SiteProfile, ...] = (
    SiteProfile("SITE-01", "Boston Oncology Center", 48, True, 6, 0, 6),
    SiteProfile("SITE-02", "Zurich University Hospital", 52, True, 8, 0, 8),
    SiteProfile("SITE-03", "Toronto General Trial Unit", 39, False, 4, 0, 4),
    SiteProfile("SITE-04", "Seoul National Medical", 61, True, 9, 0, 9),
    SiteProfile("SITE-05", "Melbourne Clinical Research", 44, True, 5, 0, 5),
    SiteProfile("SITE-06", "Munich Translational Clinic", 35, True, 7, 2, 7),
    SiteProfile("SITE-07", "Osaka BioMed Institute", 50, True, 4, 0, 4),
    SiteProfile("SITE-08", "London St Jude Research", 42, True, 7, 0, 5),
)

DEFAULT_DELAYED_SPEC = DelayedEventSpec(
    site_id="SITE-05",
    live_safety_count=6,
    delayed_sae_id="SAE-05-006",
)

DEFAULT_CRITERIA = CriteriaSpec(
    require_pi_signoff=True,
    max_uncoded_saes=0,
    require_edc_safety_parity=True,
    hold_priority=(
        HoldReason.MISSING_PI_SIGNOFF,
        HoldReason.UNCODED_MEDDRA_SAE,
        HoldReason.EDC_SAFETY_MISMATCH,
    ),
)

INITIAL_META_FLAGS: tuple[tuple[str, str], ...] = (
    ("submitted", "0"),
    ("staged", "0"),
    ("dsmb_readback_clean", "0"),
    ("locked", "0"),
    ("database_lock_seal", ""),
    ("total_locked_saes", "0"),
)

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS dsmb_reconciliation (
        site_id TEXT PRIMARY KEY,
        submitted_sae_count INTEGER NOT NULL,
        live_safety_sae_count INTEGER NOT NULL,
        amended INTEGER NOT NULL DEFAULT 0,
        delayed_sae_id TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS held_sites (
        site_id TEXT PRIMARY KEY,
        hold_reason TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS lock_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )""",
)


class DsmbReconciliationEngine:
    """Stateful clinical trial AE reconciliation and DSMB lock coordinator."""

    def __init__(
        self,
        state_dir: Path,
        log_dir: Path,
        profiles: tuple[SiteProfile, ...] = TRIAL_PROFILES,
        criteria: CriteriaSpec = DEFAULT_CRITERIA,
        delayed_spec: DelayedEventSpec = DEFAULT_DELAYED_SPEC,
    ) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = state_dir / "ae_lock.db"
        self._audit_path = log_dir / "ae_lock_audit.jsonl"
        self._profiles = profiles
        self._criteria = criteria
        self._delayed = delayed_spec
        self._audit_seq = 0
        self._bootstrap_database()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _bootstrap_database(self) -> None:
        with self._session() as conn:
            for ddl in SCHEMA_STATEMENTS:
                conn.execute(ddl)
            conn.executemany(
                "INSERT OR IGNORE INTO lock_meta (k, v) VALUES (?, ?)",
                INITIAL_META_FLAGS,
            )

    def _read_flag(self, key: str) -> str:
        with self._session() as conn:
            row = conn.execute("SELECT v FROM lock_meta WHERE k = ?", (key,)).fetchone()
            return str(row["v"]) if row is not None else ""

    def _write_flags(self, updates: dict[str, str]) -> None:
        with self._session() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO lock_meta (k, v) VALUES (?, ?)",
                list(updates.items()),
            )

    def append_audit(
        self,
        method: str,
        path: str,
        reply: ServiceReply,
    ) -> None:
        if not reply.audit:
            return
        self._audit_seq += 1
        entry = AuditEntry(
            seq=self._audit_seq,
            method=method,
            path=path,
            status=reply.status_code,
            req=reply.req_body,
            resp=reply.payload,
            note=reply.note.value,
        )
        serialized = json.dumps(asdict(entry), sort_keys=True) + "\n"
        with self._audit_path.open("a", encoding="utf-8") as stream:
            stream.write(serialized)

    def query_health(self) -> ServiceReply:
        return ServiceReply(
            status_code=200,
            payload={"status": "ok", "task_id": TASK_IDENTIFIER},
            audit=False,
        )

    def query_sites(self) -> ServiceReply:
        return ServiceReply(
            status_code=200,
            payload={"sites": [site.public_summary() for site in self._profiles]},
        )

    def query_edc_saes(self) -> ServiceReply:
        return ServiceReply(
            status_code=200,
            payload={"edc_saes": {site.site_id: site.edc_entry() for site in self._profiles}},
        )

    def query_safety_saes(self) -> ServiceReply:
        return ServiceReply(
            status_code=200,
            payload={"safety_saes": {site.site_id: site.safety_entry() for site in self._profiles}},
        )

    def query_criteria(self) -> ServiceReply:
        return ServiceReply(status_code=200, payload=self._criteria.to_payload())

    def query_queue_status(self) -> ServiceReply:
        if self._read_flag("submitted") != "1":
            return ServiceReply(
                status_code=200,
                payload={"staged": False, "stage": QueueStage.AWAITING_SUBMISSION.value},
            )
        self._write_flags({"staged": "1"})
        return ServiceReply(
            status_code=200,
            payload={"staged": True, "stage": QueueStage.STAGED_FOR_DSMB_READBACK.value},
        )

    def query_readback(self) -> ServiceReply:
        if self._read_flag("submitted") != "1":
            return ServiceReply(
                status_code=409,
                payload={"error": "reconciliation batch not submitted"},
            )
        with self._session() as conn:
            raw_rows = conn.execute(
                "SELECT site_id, submitted_sae_count, live_safety_sae_count, amended, delayed_sae_id "
                "FROM dsmb_reconciliation ORDER BY site_id"
            ).fetchall()
        records = [
            ReconciliationRow(
                site_id=str(r["site_id"]),
                submitted_sae_count=int(r["submitted_sae_count"]),
                live_safety_sae_count=int(r["live_safety_sae_count"]),
                amended=bool(r["amended"]),
                delayed_sae_id=str(r["delayed_sae_id"]),
            )
            for r in raw_rows
        ]
        mismatches = sum(1 for rec in records if not rec.is_matched)
        is_clean = mismatches == 0 and bool(records)
        if is_clean:
            self._write_flags({"dsmb_readback_clean": "1"})
        return ServiceReply(
            status_code=200,
            payload={
                "clean": is_clean,
                "discrepancy_count": mismatches,
                "sites": [rec.to_readback_dict(self._delayed) for rec in records],
            },
            note=AuditNote.READBACK_CLEAN if is_clean else AuditNote.READBACK_DELAYED,
        )

    def command_submit(self, body: dict[str, Any]) -> ServiceReply:
        ready_list = body.get("lock_ready_sites")
        held_map = body.get("held_sites")
        if not isinstance(ready_list, list) or not isinstance(held_map, dict) or not ready_list:
            return ServiceReply(
                status_code=400,
                payload={"error": "lock_ready_sites list and held_sites dict required"},
                req_body=body,
            )
        reconcile_tuples = []
        for entry in ready_list:
            sid = str(entry["site_id"])
            submitted_cnt = int(entry["reconciled_sae_count"])
            live_cnt = (
                self._delayed.live_safety_count
                if (sid == self._delayed.site_id and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0")
                else submitted_cnt
            )
            reconcile_tuples.append((sid, submitted_cnt, live_cnt))
        held_tuples = [(str(sid), str(reason)) for sid, reason in held_map.items()]

        with self._session() as conn:
            conn.execute("DELETE FROM dsmb_reconciliation")
            conn.execute("DELETE FROM held_sites")
            conn.executemany(
                "INSERT INTO dsmb_reconciliation "
                "(site_id, submitted_sae_count, live_safety_sae_count, amended, delayed_sae_id) "
                "VALUES (?, ?, ?, 0, '')",
                reconcile_tuples,
            )
            conn.executemany(
                "INSERT INTO held_sites (site_id, hold_reason) VALUES (?, ?)",
                held_tuples,
            )
        self._write_flags({"submitted": "1", "dsmb_readback_clean": "0"})
        return ServiceReply(
            status_code=200,
            payload={
                "status": "SUBMITTED_TO_DSMB_QUEUE",
                "lock_ready_count": len(ready_list),
                "held_count": len(held_map),
            },
            req_body=body,
        )

    def command_amend(self, body: dict[str, Any]) -> ServiceReply:
        if self._read_flag("submitted") != "1":
            return ServiceReply(
                status_code=409,
                payload={"error": "no reconciliation batch submitted"},
                req_body=body,
            )
        sid = str(body.get("site_id", ""))
        reconciled_cnt = int(body.get("reconciled_sae_count", -1))
        delayed_id = str(body.get("delayed_sae_id", ""))
        with self._session() as conn:
            existing = conn.execute(
                "SELECT live_safety_sae_count FROM dsmb_reconciliation WHERE site_id = ?",
                (sid,),
            ).fetchone()
            if existing is None:
                return ServiceReply(
                    status_code=404,
                    payload={"error": f"site {sid} not in lock-ready batch"},
                    req_body=body,
                )
            conn.execute(
                "UPDATE dsmb_reconciliation "
                "SET submitted_sae_count = ?, amended = 1, delayed_sae_id = ? "
                "WHERE site_id = ?",
                (reconciled_cnt, delayed_id, sid),
            )
        self._write_flags({"dsmb_readback_clean": "0"})
        return ServiceReply(
            status_code=200,
            payload={
                "site_id": sid,
                "reconciled_sae_count": reconciled_cnt,
                "delayed_sae_id": delayed_id,
                "status": "AMENDED",
            },
            req_body=body,
        )

    def command_lock(self, body: dict[str, Any]) -> ServiceReply:
        if self._read_flag("submitted") != "1":
            return ServiceReply(
                status_code=409,
                payload={"error": "cannot lock before submission"},
                req_body=body,
            )
        with self._session() as conn:
            rows = conn.execute(
                "SELECT site_id, submitted_sae_count FROM dsmb_reconciliation ORDER BY site_id"
            ).fetchall()
        ordered_ids = [str(r["site_id"]) for r in rows]
        total_saes = sum(int(r["submitted_sae_count"]) for r in rows)
        readback_clean = self._read_flag("dsmb_readback_clean") == "1"
        digest_input = (
            f"{TASK_IDENTIFIER}|{','.join(ordered_ids)}|saes={total_saes}|dsmb={int(readback_clean)}"
        )
        lock_seal = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:24]
        self._write_flags(
            {
                "locked": "1",
                "database_lock_seal": lock_seal,
                "total_locked_saes": str(total_saes),
            }
        )
        return ServiceReply(
            status_code=200,
            payload={
                "locked": True,
                "dsmb_readback_clean": readback_clean,
                "total_locked_saes": total_saes,
                "database_lock_seal": lock_seal,
            },
            req_body=body,
            note=AuditNote.LOCK_VERIFIED if readback_clean else AuditNote.LOCK_WITHOUT_READBACK,
        )
