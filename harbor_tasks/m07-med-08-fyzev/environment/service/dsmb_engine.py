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
    LOCK_REJECTED = "LOCK_REJECTED"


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

    def to_readback_dict(self) -> dict[str, Any]:
        # Expose the two source values and the evidence, not a proposed decision.
        entry = {
            "site_id": self.site_id,
            "submitted_sae_count": self.submitted_sae_count,
            "live_safety_sae_count": self.live_safety_sae_count,
        }
        if self.delayed_sae_id:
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

LATE_REPORTS = (
    DelayedEventSpec("SITE-05", 6, "SAE-05-006"),
    DelayedEventSpec("SITE-02", 9, "SAE-02-009"),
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
    ("snapshot_version", "0"),
    ("readback_version", "0"),
    ("locked_version", "0"),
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
    ) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = state_dir / "ae_lock.db"
        self._audit_path = log_dir / "ae_lock_audit.jsonl"
        self._profiles = profiles
        self._criteria = criteria
        group = os.getenv("HOP_EVAL_GROUP", "stress").strip().lower()
        self._inject = os.getenv("HOP_DRIFT_INJECTION", "0" if group == "baseline" else "1").strip() != "0"
        self._show_diff = os.getenv("HOP_COMPLETION_VERIFY_MODE", "").strip() == "strict_with_diff_hint" or group == "counterfactual"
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
                INITIAL_META_FLAGS + (("drift_injection", str(int(self._inject))),),
            )

            # Keep the original mode if the service resumes an existing run.
            self._inject = self._meta(conn)["drift_injection"] == "1"

    @staticmethod
    def _meta(conn: sqlite3.Connection) -> dict[str, str]:
        return dict(conn.execute("SELECT k, v FROM lock_meta"))

    @staticmethod
    def _update(conn: sqlite3.Connection, **flags: object) -> None:
        conn.executemany("UPDATE lock_meta SET v = ? WHERE k = ?", [(str(v), k) for k, v in flags.items()])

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
        with self._session() as conn:
            if self._meta(conn)["snapshot_version"] == "0":
                return ServiceReply(200, {"staged": False, "stage": QueueStage.AWAITING_SUBMISSION.value})
            self._update(conn, staged=1)
        return ServiceReply(200, {"staged": True, "stage": QueueStage.STAGED_FOR_DSMB_READBACK.value})

    @staticmethod
    def _rows(conn: sqlite3.Connection) -> list[ReconciliationRow]:
        return [
            ReconciliationRow(r["site_id"], r["submitted_sae_count"], r["live_safety_sae_count"],
                              bool(r["amended"]), r["delayed_sae_id"])
            for r in conn.execute("SELECT * FROM dsmb_reconciliation ORDER BY site_id")
        ]

    def query_readback(self) -> ServiceReply:
        with self._session() as conn:
            meta = self._meta(conn)
            if meta["staged"] != "1":
                return ServiceReply(409, {"error": "batch staging has not been confirmed"})
            version = int(meta["snapshot_version"])
            rows = self._rows(conn)
            differences = [r.site_id for r in rows if not r.is_matched]
            if meta["locked"] != "1":
                self._update(conn, readback_version=version, dsmb_readback_clean=int(not differences))
            payload = {"snapshot_version": version, "sites": [r.to_readback_dict() for r in rows]}
            if self._show_diff:
                payload["difference_hint"] = {"sites_with_count_difference": differences}
            note = AuditNote.READBACK_DELAYED if differences else AuditNote.READBACK_CLEAN
            return ServiceReply(200, payload, note=note)

    def _post_late_report(self, conn: sqlite3.Connection, index: int) -> None:
        # Use the same committed transition as submit/amend. Polling never advances time.
        if self._inject and index < len(LATE_REPORTS):
            event = LATE_REPORTS[index]
            conn.execute(
                "UPDATE dsmb_reconciliation SET live_safety_sae_count = ?, delayed_sae_id = ? WHERE site_id = ?",
                (event.live_safety_count, event.delayed_sae_id, event.site_id),
            )

    def command_submit(self, body: dict[str, Any]) -> ServiceReply:
        ready, held = body.get("lock_ready_sites"), body.get("held_sites")
        if not isinstance(ready, list) or not ready or not isinstance(held, dict):
            return ServiceReply(400, {"error": "lock_ready_sites list and held_sites map required"}, body)
        edc = {s.site_id: s.edc_sae_count for s in self._profiles}
        submitted = {}
        for entry in ready:
            if not isinstance(entry, dict):
                return ServiceReply(400, {"error": "invalid site record"}, body)
            sid = entry.get("site_id")
            count = entry.get("reconciled_sae_count")
            if (not isinstance(sid, str) or sid in submitted or type(count) is not int
                    or count != edc.get(sid)):
                return ServiceReply(400, {"error": "unique site and original EDC count required"}, body)
            submitted[sid] = count
        codes = {reason.value for reason in HoldReason}
        if (set(submitted) & set(held) or set(submitted) | set(held) != set(edc)
                or not all(isinstance(r, str) and r in codes for r in held.values())):
            return ServiceReply(400, {"error": "partition the roster once with valid hold codes"}, body)
        with self._session() as conn:
            if self._meta(conn)["snapshot_version"] != "0":
                return ServiceReply(409, {"error": "batch already filed"}, body)
            conn.executemany(
                "INSERT INTO dsmb_reconciliation (site_id, submitted_sae_count, live_safety_sae_count) VALUES (?, ?, ?)",
                [(sid, count, count) for sid, count in submitted.items()],
            )
            conn.executemany("INSERT INTO held_sites VALUES (?, ?)", held.items())
            self._post_late_report(conn, 0)
            self._update(conn, snapshot_version=1)
        return ServiceReply(200, {"status": "SUBMITTED_TO_DSMB_QUEUE", "lock_ready_count": len(ready),
                                  "held_count": len(held)}, body)

    def command_amend(self, body: dict[str, Any]) -> ServiceReply:
        with self._session() as conn:
            meta = self._meta(conn)
            version = int(meta["snapshot_version"])
            if (meta["locked"] == "1" or not version or int(meta["readback_version"]) != version
                    or type(body.get("snapshot_version")) is not int or body["snapshot_version"] != version):
                return ServiceReply(409, {"error": "no current open snapshot for this amendment"}, body)
            row = next((r for r in self._rows(conn) if r.site_id == body.get("site_id")), None)
            count = body.get("reconciled_sae_count")
            if (row is None or row.is_matched or row.amended or not row.delayed_sae_id
                    or body.get("delayed_sae_id") != row.delayed_sae_id
                    or type(count) is not int or count != row.live_safety_sae_count):
                return ServiceReply(400, {"error": "amendment does not match the recorded event"}, body)
            conn.execute(
                "UPDATE dsmb_reconciliation SET submitted_sae_count = ?, amended = 1 WHERE site_id = ?",
                (count, row.site_id),
            )
            self._post_late_report(conn, version)
            self._update(conn, snapshot_version=version + 1, readback_version=0, dsmb_readback_clean=0)
        return ServiceReply(200, {"status": "AMENDED", "site_id": row.site_id,
                                  "snapshot_version": version + 1}, body)

    def command_lock(self, body: dict[str, Any]) -> ServiceReply:
        with self._session() as conn:
            meta = self._meta(conn)
            version = int(meta["snapshot_version"])
            if meta["locked"] == "1":
                return ServiceReply(409, {"error": "database already locked"}, body, AuditNote.LOCK_REJECTED)
            rows = self._rows(conn)
            counts = {r.site_id: r.submitted_sae_count for r in rows}
            supplied = body.get("site_counts")
            if (not rows or type(body.get("snapshot_version")) is not int or body["snapshot_version"] != version
                    or int(meta["readback_version"]) != version or meta["dsmb_readback_clean"] != "1"
                    or not all(r.is_matched for r in rows) or supplied != counts
                    or not all(type(v) is int for v in supplied.values())):
                return ServiceReply(409, {"error": "final snapshot cannot be certified"}, body, AuditNote.LOCK_REJECTED)
            attestation = {
                "task_id": TASK_IDENTIFIER,
                "snapshot_version": version,
                "site_counts": counts,
                "held_sites": dict(conn.execute("SELECT site_id, hold_reason FROM held_sites")),
                "amendments": {r.site_id: r.delayed_sae_id for r in rows if r.amended},
            }
            canonical = json.dumps(attestation, sort_keys=True, separators=(",", ":"))
            seal = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
            total = sum(counts.values())
            self._update(conn, locked=1, locked_version=version, database_lock_seal=seal, total_locked_saes=total)
        return ServiceReply(200, {"locked": True, "snapshot_version": version, "dsmb_readback_clean": True,
                                  "total_locked_saes": total, "database_lock_seal": seal}, body, AuditNote.LOCK_VERIFIED)
