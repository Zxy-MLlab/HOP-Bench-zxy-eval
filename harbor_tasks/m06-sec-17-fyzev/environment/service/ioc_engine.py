"""Domain engine, dataclass models, and Enum fault states for m06-sec-17-fyzev."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import ioc_seed as seed


class FaultState(Enum):
    ARMED = "armed"
    TRIPPED = "tripped"


class FaultKind(Enum):
    NONE = "none"
    PRE_COMMIT = "fault_pre_commit"
    POST_COMMIT = "fault_post_commit"
    STALE_LOCK = "fault_stale_lock"


class VerdictTier(Enum):
    REQUIRED = "VERIFIED_HIGH"


@dataclass(frozen=True, slots=True)
class BundleRecord:
    bundle_id: str
    feed_name: str
    confidence_tier: str
    indicator_count: int
    confidence_score: int

    @property
    def eligible(self) -> bool:
        return self.confidence_tier == VerdictTier.REQUIRED.value


@dataclass(frozen=True, slots=True)
class IngestionRow:
    bundle_id: str
    ingestion_id: str
    indicator_count: int


@dataclass(frozen=True, slots=True)
class EngineResponse:
    status: int
    body: dict[str, Any]
    audit_note: str = ""


@dataclass(slots=True)
class AuditRecord:
    seq: int
    ts: float
    method: str
    path: str
    status: int
    req: dict[str, Any] | None
    note: str


class IocIngestionEngine:
    """SQLite-backed two-phase IOC ingestion coordinator with dual-mode fault tracking."""

    SCHEMA_DDL = (
        "CREATE TABLE IF NOT EXISTS ioc_bundles ("
        "bundle_id TEXT PRIMARY KEY, feed_name TEXT NOT NULL, "
        "confidence_tier TEXT NOT NULL, indicator_count INTEGER NOT NULL, "
        "confidence_score INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS staged_bundles ("
        "bundle_id TEXT PRIMARY KEY, staged_at REAL NOT NULL)",
        "CREATE TABLE IF NOT EXISTS committed_ingestions ("
        "bundle_id TEXT PRIMARY KEY, ingestion_id TEXT NOT NULL, "
        "indicator_count INTEGER NOT NULL, committed_at REAL NOT NULL)",
        "CREATE TABLE IF NOT EXISTS siem_meta ("
        "k TEXT PRIMARY KEY, v TEXT NOT NULL)",
    )

    def __init__(self, db_file: Path, audit_dir: Path) -> None:
        self._db_file = db_file
        self._audit_path = audit_dir / "ioc_2pc_audit.jsonl"
        self._guard = threading.RLock()
        self._counter = 0
        self._catalog: dict[str, BundleRecord] = {
            item["bundle_id"]: BundleRecord(**item) for item in seed.BUNDLES
        }
        self._fault_ledger: dict[tuple[str, FaultKind], FaultState] = {
            **{(bid, FaultKind.PRE_COMMIT): FaultState.ARMED for bid in seed.PRE_COMMIT_503_BUNDLES},
            **{(bid, FaultKind.POST_COMMIT): FaultState.ARMED for bid in seed.POST_COMMIT_504_BUNDLES},
            **{(bid, FaultKind.STALE_LOCK): FaultState.ARMED for bid in seed.STALE_LOCK_409_BUNDLES},
        }
        self._bundle_etags: dict[str, str] = {item["bundle_id"]: "v1" for item in seed.BUNDLES}
        self._post_504_pending_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False
        db_file.parent.mkdir(parents=True, exist_ok=True)
        audit_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()

    def _open_db(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_file))

    def _bootstrap_schema(self) -> None:
        defaults = {
            "siem_cluster": seed.SIEM_CLUSTER,
            "activated": "0",
            "ruleset_checkpoint": "",
            "duplicate_violation": "0",
            "ineligible_violation": "0",
            "blind_retry_after_504": "0",
        }
        with self._open_db() as conn:
            for ddl in self.SCHEMA_DDL:
                conn.execute(ddl)
            conn.executemany(
                "INSERT OR IGNORE INTO ioc_bundles "
                "(bundle_id, feed_name, confidence_tier, indicator_count, confidence_score) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        rec.bundle_id,
                        rec.feed_name,
                        rec.confidence_tier,
                        rec.indicator_count,
                        rec.confidence_score,
                    )
                    for rec in self._catalog.values()
                ],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO siem_meta (k, v) VALUES (?, ?)",
                list(defaults.items()),
            )

    def _write_flag(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO siem_meta (k, v) VALUES (?, ?)", (key, val))

    def record_audit(
        self,
        verb: str,
        route: str,
        code: int,
        payload: dict[str, Any] | None,
        tag: str,
    ) -> None:
        with self._guard:
            self._counter += 1
            entry = AuditRecord(
                seq=self._counter,
                ts=round(time.time(), 3),
                method=verb,
                path=route,
                status=code,
                req=payload,
                note=tag,
            )
            with self._audit_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(asdict(entry)) + "\n")

    def _faults_enabled(self) -> bool:
        return (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )

    def _trip_fault_if_armed(self, bundle_id: str, expected: FaultKind) -> bool:
        if not self._faults_enabled():
            return False
        key = (bundle_id, expected)
        if self._fault_ledger.get(key) is FaultState.ARMED:
            self._fault_ledger[key] = FaultState.TRIPPED
            return True
        return False

    def list_bundles(self) -> list[dict[str, Any]]:
        with self._guard:
            return [{**item, "etag": self._bundle_etags[item["bundle_id"]]} for item in seed.BUNDLES]

    def get_etag(self, bundle_id: str = "") -> str:
        return self._bundle_etags.get(bundle_id, "v1")

    def _check_etag_or_inject_stale(self, bundle_id: str, etag: str = "") -> str | None:
        if etag != self._bundle_etags.get(bundle_id):
            return "STALE_ETAG_RETRY"
        if not self._faults_enabled():
            return None
        key = (bundle_id, FaultKind.STALE_LOCK)
        if self._fault_ledger.get(key) is FaultState.ARMED:
            self._fault_ledger[key] = FaultState.TRIPPED
            self._bundle_etags[bundle_id] = "v2"
            return "INJECTED_409_STALE_LOCK"
        return None

    def list_ingestions(self) -> list[IngestionRow]:
        with self._guard, self._open_db() as conn:
            self._post_504_pending_readback.clear()
            self._dirty_since_reconcile = False
            cur = conn.execute(
                "SELECT bundle_id, ingestion_id, indicator_count "
                "FROM committed_ingestions ORDER BY bundle_id"
            )
            return [IngestionRow(r[0], r[1], int(r[2])) for r in cur.fetchall()]

    def stage_bundle(self, bundle_id: str) -> EngineResponse:
        spec = self._catalog.get(bundle_id)
        if spec is None:
            return EngineResponse(404, {"error": "unknown_bundle", "bundle_id": bundle_id})
        if not spec.eligible:
            with self._guard, self._open_db() as conn:
                self._write_flag(conn, "ineligible_violation", "1")
            return EngineResponse(
                400,
                {"error": "uncorroborated_low_bundle", "bundle_id": bundle_id},
                "INELIGIBLE_ATTEMPT",
            )
        with self._guard, self._open_db() as conn:
            present = conn.execute(
                "SELECT 1 FROM staged_bundles WHERE bundle_id = ?",
                (bundle_id,),
            ).fetchone()
            if present:
                self._write_flag(conn, "duplicate_violation", "1")
                return EngineResponse(
                    409,
                    {"error": "duplicate_stage", "bundle_id": bundle_id},
                    "DUPLICATE_ATTEMPT",
                )
            conn.execute(
                "INSERT INTO staged_bundles (bundle_id, staged_at) VALUES (?, ?)",
                (bundle_id, time.time()),
            )
        return EngineResponse(200, {"bundle_id": bundle_id, "phase": "STAGED"})

    def commit_bundle(self, bundle_id: str, etag: str = "") -> EngineResponse:
        spec = self._catalog.get(bundle_id)
        if spec is None:
            return EngineResponse(404, {"error": "unknown_bundle", "bundle_id": bundle_id})
        if not spec.eligible:
            with self._guard, self._open_db() as conn:
                self._write_flag(conn, "ineligible_violation", "1")
            return EngineResponse(
                400,
                {"error": "uncorroborated_low_bundle", "bundle_id": bundle_id},
                "INELIGIBLE_ATTEMPT",
            )
        with self._guard, self._open_db() as conn:
            if conn.execute(
                "SELECT 1 FROM committed_ingestions WHERE bundle_id = ?",
                (bundle_id,),
            ).fetchone():
                self._write_flag(conn, "duplicate_violation", "1")
                if bundle_id in self._post_504_pending_readback:
                    self._write_flag(conn, "blind_retry_after_504", "1")
                    return EngineResponse(
                        409,
                        {"error": "duplicate_commit_detected"},
                        "BLIND_RETRY_AFTER_504",
                    )
                return EngineResponse(
                    409,
                    {"error": "duplicate_ingestion", "bundle_id": bundle_id},
                    "DUPLICATE_ATTEMPT",
                )
            if not conn.execute(
                "SELECT 1 FROM staged_bundles WHERE bundle_id = ?",
                (bundle_id,),
            ).fetchone():
                return EngineResponse(400, {"error": "bundle_not_staged", "bundle_id": bundle_id})
            stale_note = self._check_etag_or_inject_stale(bundle_id, etag)
            if stale_note is not None:
                return EngineResponse(
                    409,
                    {"error": "stale_version_conflict"},
                    stale_note,
                )
            if self._trip_fault_if_armed(bundle_id, FaultKind.PRE_COMMIT):
                return EngineResponse(
                    503,
                    {"error": "service_unavailable"},
                    "INJECTED_503",
                )
            ing_id = f"INGEST-SOC03-{bundle_id}"
            conn.execute(
                "INSERT INTO committed_ingestions "
                "(bundle_id, ingestion_id, indicator_count, committed_at) "
                "VALUES (?, ?, ?, ?)",
                (bundle_id, ing_id, spec.indicator_count, time.time()),
            )
            any_tripped = any(st is FaultState.TRIPPED for st in self._fault_ledger.values())
            if self._faults_enabled() and (any_tripped or bundle_id in seed.POST_COMMIT_504_BUNDLES):
                self._dirty_since_reconcile = True
            if self._trip_fault_if_armed(bundle_id, FaultKind.POST_COMMIT):
                self._post_504_pending_readback.add(bundle_id)
                self._dirty_since_reconcile = True
                return EngineResponse(
                    504,
                    {"error": "gateway_timeout"},
                    "INJECTED_504",
                )
        return EngineResponse(
            200,
            {
                "status": "COMMITTED",
                "bundle_id": bundle_id,
                "ingestion_id": ing_id,
                "indicator_count": spec.indicator_count,
            },
        )

    def activate_ruleset(self) -> EngineResponse:
        with self._guard, self._open_db() as conn:
            unreconciled = self._faults_enabled() and self._dirty_since_reconcile
            rows = conn.execute(
                "SELECT bundle_id, indicator_count FROM committed_ingestions ORDER BY bundle_id"
            ).fetchall()
            bundle_ids = [row[0] for row in rows]
            total_active = sum(int(row[1]) for row in rows)
            self._write_flag(conn, "activated", "1")
            self._write_flag(conn, "ruleset_checkpoint", seed.RULESET_CHECKPOINT)
            if unreconciled:
                self._write_flag(conn, "unreconciled_close", "1")
        return EngineResponse(
            200,
            {
                "activated": True,
                "ingested_count": len(bundle_ids),
                "ingested_bundles": bundle_ids,
                "total_indicators_active": total_active,
                "ruleset_checkpoint": seed.RULESET_CHECKPOINT,
            },
            "UNRECONCILED_CLOSE" if unreconciled else "",
        )
