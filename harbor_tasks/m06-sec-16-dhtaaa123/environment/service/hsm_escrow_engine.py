#!/usr/bin/env python3
"""Escrow state machine, dataclass models, and Enum states for m06-sec-16-dhtaaa123."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum, auto
import itertools
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable

import hsm_seed as cfg


class EscrowStage(IntEnum):
    IDLE = auto()
    WRAPPED = auto()
    SEALED = auto()


class FaultSpec(Enum):
    PRE_COMMIT = (503, "hsm_partition_busy", "fault_pre_commit", "INJECTED_503")
    POST_COMMIT = (504, "smartcard_ack_timeout", "fault_post_commit", "INJECTED_504")

    def build_error(self, shard_id: str) -> HsmDomainError:
        code, err_key, mode_name, audit_tag = self.value
        body: dict[str, Any] = {
            "error": err_key,
            "fault_mode": mode_name,
            "shard_id": shard_id,
        }
        if self is FaultSpec.PRE_COMMIT:
            body["committed"] = False
        return HsmDomainError(status=code, payload=body, note=audit_tag)


@dataclass
class HsmDomainError(Exception):
    status: int
    payload: dict[str, Any]
    note: str = ""


@dataclass(frozen=True, slots=True)
class KeyShardModel:
    shard_id: str
    key_label: str
    attestation_state: str
    weight_bits: int
    slot: int

    def verified(self) -> bool:
        return self.attestation_state == "ATTESTED"


@dataclass(frozen=True, slots=True)
class EscrowSnapshot:
    sealed_rows: tuple[tuple[str, str, int], ...]

    def as_ledger_dict(self) -> dict[str, Any]:
        return {
            "sealed": [
                {"shard_id": sid, "escrow_receipt": rec, "weight_bits": bits}
                for sid, rec, bits in self.sealed_rows
            ]
        }

    def as_closure_dict(self, digest: str) -> dict[str, Any]:
        ids = [sid for sid, _, _ in self.sealed_rows]
        bits_sum = sum(bits for _, _, bits in self.sealed_rows)
        return {
            "closed": True,
            "sealed_count": len(ids),
            "sealed_shards": ids,
            "total_sealed_bits": bits_sum,
            "ceremony_digest": digest,
        }


@dataclass
class JsonlAuditSink:
    log_path: Path
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _ticks: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    def emit(
        self,
        verb: str,
        route: str,
        http_code: int,
        req_obj: dict[str, Any] | None,
        note: str = "",
    ) -> None:
        with self._lock:
            payload = {
                "seq": next(self._ticks),
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "status": http_code,
                "req": req_obj,
                "note": note,
            }
            with self.log_path.open("a", encoding="utf-8") as handle:
                json.dump(payload, handle)
                handle.write("\n")


@dataclass
class HsmEscrowEngine:
    db_path: Path
    log_dir: Path
    audit_sink: JsonlAuditSink = field(init=False)
    _mutex: threading.RLock = field(init=False, default_factory=threading.RLock)
    _shards: dict[str, KeyShardModel] = field(init=False)
    _fault_history: set[str] = field(init=False, default_factory=set)

    def __post_init__(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_sink = JsonlAuditSink(self.log_dir / "hsm_2pc_audit.jsonl")
        self._shards = {
            row["shard_id"]: KeyShardModel(**row) for row in cfg.SHARDS
        }
        self._init_schema()

    def _run_db(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        with self._mutex:
            conn = sqlite3.connect(str(self.db_path))
            try:
                out = fn(conn)
                conn.commit()
                return out
            except HsmDomainError:
                conn.commit()
                raise
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        tables = [
            (
                "key_shards",
                "shard_id TEXT PRIMARY KEY, key_label TEXT NOT NULL, "
                "attestation_state TEXT NOT NULL, weight_bits INTEGER NOT NULL, slot INTEGER NOT NULL",
            ),
            ("wrapped_shards", "shard_id TEXT PRIMARY KEY, wrapped_at REAL NOT NULL"),
            (
                "sealed_escrow",
                "shard_id TEXT PRIMARY KEY, escrow_receipt TEXT NOT NULL, "
                "weight_bits INTEGER NOT NULL, sealed_at REAL NOT NULL",
            ),
            ("ceremony_meta", "k TEXT PRIMARY KEY, v TEXT NOT NULL"),
        ]
        meta_seed = [
            ("ceremony_id", cfg.CEREMONY_ID),
            ("closed", "0"),
            ("ceremony_digest", ""),
            ("duplicate_violation", "0"),
            ("ineligible_violation", "0"),
        ]

        def setup(conn: sqlite3.Connection) -> None:
            for tbl_name, cols in tables:
                conn.execute(f"CREATE TABLE IF NOT EXISTS {tbl_name} ({cols})")
            for sh in self._shards.values():
                conn.execute(
                    "INSERT OR IGNORE INTO key_shards VALUES (?, ?, ?, ?, ?)",
                    (sh.shard_id, sh.key_label, sh.attestation_state, sh.weight_bits, sh.slot),
                )
            conn.executemany(
                "INSERT OR IGNORE INTO ceremony_meta (k, v) VALUES (?, ?)",
                meta_seed,
            )

        self._run_db(setup)

    def _flag_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO ceremony_meta (k, v) VALUES (?, ?)",
            (key, value),
        )

    def _probe_stage(self, conn: sqlite3.Connection, shard_id: str) -> EscrowStage:
        row = conn.execute(
            "SELECT "
            "EXISTS(SELECT 1 FROM wrapped_shards WHERE shard_id = ?), "
            "EXISTS(SELECT 1 FROM sealed_escrow WHERE shard_id = ?)",
            (shard_id, shard_id),
        ).fetchone()
        if row[1]:
            return EscrowStage.SEALED
        if row[0]:
            return EscrowStage.WRAPPED
        return EscrowStage.IDLE

    def _require_attested(self, conn: sqlite3.Connection, shard_id: str) -> KeyShardModel:
        shard = self._shards.get(shard_id)
        if shard is None:
            raise HsmDomainError(404, {"error": "unknown_shard", "shard_id": shard_id})
        if not shard.verified():
            self._flag_meta(conn, "ineligible_violation", "1")
            raise HsmDomainError(
                400,
                {"error": "unverified_checksum_shard", "shard_id": shard_id},
                "INELIGIBLE_ATTEMPT",
            )
        return shard

    def snapshot_escrow(self) -> EscrowSnapshot:
        def query(conn: sqlite3.Connection) -> EscrowSnapshot:
            rows = conn.execute(
                "SELECT shard_id, escrow_receipt, weight_bits "
                "FROM sealed_escrow ORDER BY shard_id"
            ).fetchall()
            return EscrowSnapshot(tuple((r[0], r[1], int(r[2])) for r in rows))

        return self._run_db(query)

    def wrap_key_shard(self, shard_id: str) -> dict[str, Any]:
        def action(conn: sqlite3.Connection) -> dict[str, Any]:
            self._require_attested(conn, shard_id)
            if self._probe_stage(conn, shard_id) >= EscrowStage.WRAPPED:
                self._flag_meta(conn, "duplicate_violation", "1")
                raise HsmDomainError(
                    409,
                    {"error": "duplicate_wrap", "shard_id": shard_id},
                    "DUPLICATE_ATTEMPT",
                )
            conn.execute(
                "INSERT INTO wrapped_shards (shard_id, wrapped_at) VALUES (?, ?)",
                (shard_id, time.time()),
            )
            return {"shard_id": shard_id, "phase": EscrowStage.WRAPPED.name}

        return self._run_db(action)

    def seal_key_shard(self, shard_id: str) -> dict[str, Any]:
        def action(conn: sqlite3.Connection) -> dict[str, Any]:
            shard = self._require_attested(conn, shard_id)
            stage = self._probe_stage(conn, shard_id)
            if stage is EscrowStage.SEALED:
                self._flag_meta(conn, "duplicate_violation", "1")
                raise HsmDomainError(
                    409,
                    {"error": "duplicate_seal", "shard_id": shard_id},
                    "DUPLICATE_ATTEMPT",
                )
            if stage is EscrowStage.IDLE:
                raise HsmDomainError(
                    400, {"error": "shard_not_wrapped", "shard_id": shard_id}
                )
            faults_active = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            if faults_active and shard_id == cfg.PRE_COMMIT_503_SHARD and shard_id not in self._fault_history:
                self._fault_history.add(shard_id)
                raise FaultSpec.PRE_COMMIT.build_error(shard_id)
            receipt = f"HSM-SEAL-{shard_id}-9029"
            conn.execute(
                "INSERT INTO sealed_escrow (shard_id, escrow_receipt, weight_bits, sealed_at) "
                "VALUES (?, ?, ?, ?)",
                (shard_id, receipt, shard.weight_bits, time.time()),
            )
            if faults_active and shard_id == cfg.POST_COMMIT_504_SHARD and shard_id not in self._fault_history:
                self._fault_history.add(shard_id)
                raise FaultSpec.POST_COMMIT.build_error(shard_id)
            return {
                "status": EscrowStage.SEALED.name,
                "shard_id": shard_id,
                "escrow_receipt": receipt,
                "weight_bits": shard.weight_bits,
            }

        return self._run_db(action)

    def close_ceremony(self) -> dict[str, Any]:
        def action(conn: sqlite3.Connection) -> dict[str, Any]:
            rows = conn.execute(
                "SELECT shard_id, escrow_receipt, weight_bits "
                "FROM sealed_escrow ORDER BY shard_id"
            ).fetchall()
            snap = EscrowSnapshot(tuple((r[0], r[1], int(r[2])) for r in rows))
            self._flag_meta(conn, "closed", "1")
            self._flag_meta(conn, "ceremony_digest", cfg.CEREMONY_DIGEST)
            return snap.as_closure_dict(cfg.CEREMONY_DIGEST)

        return self._run_db(action)
