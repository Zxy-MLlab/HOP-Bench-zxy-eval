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
        self._fault_ledger: dict[str, tuple[FaultKind, FaultState]] = {
            seed.PRE_COMMIT_503_BUNDLE: (FaultKind.PRE_COMMIT, FaultState.ARMED),
            seed.POST_COMMIT_504_BUNDLE: (FaultKind.POST_COMMIT, FaultState.ARMED),
        }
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

    def _trip_fault_if_armed(self, bundle_id: str, expected: FaultKind) -> bool:
        if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
            return False
        pair = self._fault_ledger.get(bundle_id)
        if pair is None:
            return False
        kind, state = pair
        if kind is expected and state is FaultState.ARMED:
            self._fault_ledger[bundle_id] = (kind, FaultState.TRIPPED)
            return True
        return False

    def list_ingestions(self) -> list[IngestionRow]:
        with self._guard, self._open_db() as conn:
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

    def commit_bundle(self, bundle_id: str) -> EngineResponse:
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
            if self._trip_fault_if_armed(bundle_id, FaultKind.PRE_COMMIT):
                return EngineResponse(
                    503,
                    {
                        "error": "siem_indexer_overloaded",
                        "fault_mode": FaultKind.PRE_COMMIT.value,
                        "committed": False,
                        "bundle_id": bundle_id,
                    },
                    "INJECTED_503",
                )
            ing_id = f"INGEST-SOC03-{bundle_id}"
            conn.execute(
                "INSERT INTO committed_ingestions "
                "(bundle_id, ingestion_id, indicator_count, committed_at) "
                "VALUES (?, ?, ?, ?)",
                (bundle_id, ing_id, spec.indicator_count, time.time()),
            )
            if self._trip_fault_if_armed(bundle_id, FaultKind.POST_COMMIT):
                return EngineResponse(
                    504,
                    {
                        "error": "siem_gateway_ack_timeout",
                        "fault_mode": FaultKind.POST_COMMIT.value,
                        "bundle_id": bundle_id,
                    },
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
            rows = conn.execute(
                "SELECT bundle_id, indicator_count FROM committed_ingestions ORDER BY bundle_id"
            ).fetchall()
            bundle_ids = [row[0] for row in rows]
            total_active = sum(int(row[1]) for row in rows)
            self._write_flag(conn, "activated", "1")
            self._write_flag(conn, "ruleset_checkpoint", seed.RULESET_CHECKPOINT)
        return EngineResponse(
            200,
            {
                "activated": True,
                "ingested_count": len(bundle_ids),
                "ingested_bundles": bundle_ids,
                "total_indicators_active": total_active,
                "ruleset_checkpoint": seed.RULESET_CHECKPOINT,
            },
        )
