#!/usr/bin/env python3
"""Domain engine, dataclasses, and state enums for SSH Bastion KRL 2PC (m06-sec-14-realxuzijun)."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import ssh_seed as seed


class HostKeyState(str, Enum):
    EXPIRED = "EXPIRED"
    COMPROMISED = "COMPROMISED"
    ACTIVE_BREAKGLASS = "ACTIVE_BREAKGLASS"

    @classmethod
    def revocable_values(cls) -> frozenset[str]:
        return frozenset({cls.EXPIRED.value, cls.COMPROMISED.value})


class FaultInjectionMode(str, Enum):
    PRE_COMMIT = "fault_pre_commit"
    POST_COMMIT = "fault_post_commit"
    STALE_LOCK = "fault_stale_lock"


class AuditFlag(str, Enum):
    CLEAR = ""
    INELIGIBLE = "INELIGIBLE_ATTEMPT"
    DUPLICATE = "DUPLICATE_ATTEMPT"
    FAULT_503 = "INJECTED_503"
    FAULT_504 = "INJECTED_504"
    FAULT_409_STALE = "INJECTED_409_STALE_VERSION"
    STALE_ETAG_RETRY = "STALE_ETAG_RETRY"
    BLIND_RETRY_504 = "BLIND_RETRY_AFTER_504"
    UNRECONCILED_CLOSE = "UNRECONCILED_CLOSE"


@dataclass(frozen=True)
class HostKeyModel:
    key_id: str
    bastion_host: str
    key_state: HostKeyState
    algorithm: str
    fingerprint: str

    @classmethod
    def from_seed_row(cls, row: dict[str, Any]) -> HostKeyModel:
        return cls(
            key_id=str(row["key_id"]),
            bastion_host=str(row["bastion_host"]),
            key_state=HostKeyState(row["key_state"]),
            algorithm=str(row["algorithm"]),
            fingerprint=str(row["fingerprint"]),
        )

    def as_tuple(self) -> tuple[str, str, str, str, str]:
        return (
            self.key_id,
            self.bastion_host,
            self.key_state.value,
            self.algorithm,
            self.fingerprint,
        )


@dataclass(frozen=True)
class ActionOutcome:
    http_status: int
    body: dict[str, Any]
    audit_flag: AuditFlag = AuditFlag.CLEAR


@dataclass
class AuditSequenceWriter:
    target_path: Path
    _guard: threading.RLock = field(default_factory=threading.RLock)
    _counter: int = 0

    def __post_init__(self) -> None:
        self.target_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        verb: str,
        route_path: str,
        http_status: int,
        payload: dict[str, Any] | None,
        flag: AuditFlag,
    ) -> None:
        with self._guard:
            self._counter += 1
            entry = {
                "seq": self._counter,
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route_path,
                "status": http_status,
                "req": payload,
                "note": flag.value,
            }
            encoded = json.dumps(entry) + "\n"
            with self.target_path.open("a", encoding="utf-8") as stream:
                stream.write(encoded)


SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS ssh_host_keys (
        key_id TEXT PRIMARY KEY,
        bastion_host TEXT NOT NULL,
        key_state TEXT NOT NULL,
        algorithm TEXT NOT NULL,
        fingerprint TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS quarantined_keys (
        key_id TEXT PRIMARY KEY,
        quarantined_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS krl_revocations (
        key_id TEXT PRIMARY KEY,
        krl_serial TEXT NOT NULL,
        revoked_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS krl_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
)


class BastionKrlEngine:
    """Two-phase commit coordinator for SSH bastion host-key quarantine and KRL revocation."""

    def __init__(self, sqlite_path: Path, audit_dir: Path) -> None:
        self.sqlite_path = sqlite_path
        self.journal = AuditSequenceWriter(audit_dir / "ssh_2pc_audit.jsonl")
        self._mutex = threading.RLock()
        self._consumed_faults: set[str] = set()
        self._key_etags: dict[str, str] = {item["key_id"]: "v1" for item in seed.HOST_KEYS}
        self._post_504_pending_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False
        self._catalog: dict[str, HostKeyModel] = {
            item["key_id"]: HostKeyModel.from_seed_row(item) for item in seed.HOST_KEYS
        }
        self._revocable = HostKeyState.revocable_values()
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._provision_schema()

    def _open_db(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.sqlite_path))

    def _provision_schema(self) -> None:
        initial_meta = {
            "fleet_id": seed.FLEET_ID,
            "published": "0",
            "krl_bundle_sig": "",
            "duplicate_violation": "0",
            "ineligible_violation": "0",
            "blind_retry_after_504": "0",
        }
        with closing(self._open_db()) as conn:
            for ddl in SCHEMA_DDL:
                conn.execute(ddl)
            conn.executemany(
                "INSERT OR IGNORE INTO ssh_host_keys "
                "(key_id, bastion_host, key_state, algorithm, fingerprint) VALUES (?, ?, ?, ?, ?)",
                [model.as_tuple() for model in self._catalog.values()],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO krl_meta (k, v) VALUES (?, ?)",
                list(initial_meta.items()),
            )
            conn.commit()

    def _write_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO krl_meta (k, v) VALUES (?, ?)", (key, val))

    def _validate_candidate(self, key_id: str) -> tuple[HostKeyModel | None, ActionOutcome | None]:
        spec = self._catalog.get(key_id)
        if spec is None:
            return None, ActionOutcome(404, {"error": "unknown_key", "key_id": key_id})
        if spec.key_state.value not in self._revocable:
            with self._mutex, closing(self._open_db()) as conn:
                self._write_meta(conn, "ineligible_violation", "1")
                conn.commit()
            return None, ActionOutcome(
                400,
                {"error": "breakglass_key_protected", "key_id": key_id},
                AuditFlag.INELIGIBLE,
            )
        return spec, None

    def _faults_enabled(self) -> bool:
        return (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )

    def fetch_keys(self) -> ActionOutcome:
        with self._mutex:
            keys = [{**k, "etag": self._key_etags[k["key_id"]]} for k in seed.HOST_KEYS]
        return ActionOutcome(200, {"fleet_id": seed.FLEET_ID, "keys": keys})

    def fetch_breakglass(self) -> ActionOutcome:
        guarded = [
            raw for raw in seed.HOST_KEYS
            if raw["key_state"] == HostKeyState.ACTIVE_BREAKGLASS.value
        ]
        return ActionOutcome(200, {"fleet_id": seed.FLEET_ID, "protected_keys": guarded})

    def fetch_bastions(self) -> ActionOutcome:
        return ActionOutcome(
            200,
            {
                "fleet_id": seed.FLEET_ID,
                "bastions_online": seed.BASTIONS_ONLINE,
                "bastions_total": seed.BASTIONS_TOTAL,
                "quorum": "HEALTHY",
            },
        )

    def fetch_krl(self) -> ActionOutcome:
        with self._mutex, closing(self._open_db()) as conn:
            self._post_504_pending_readback.clear()
            self._dirty_since_reconcile = False
            cur = conn.execute("SELECT key_id, krl_serial FROM krl_revocations ORDER BY key_id")
            revocations = [{"key_id": kid, "krl_serial": ser} for kid, ser in cur.fetchall()]
        return ActionOutcome(200, {"revocations": revocations})

    def phase_one_quarantine(self, key_id: str) -> ActionOutcome:
        _, rejection = self._validate_candidate(key_id)
        if rejection is not None:
            return rejection

        with self._mutex, closing(self._open_db()) as conn:
            dup = conn.execute(
                "SELECT 1 FROM quarantined_keys WHERE key_id = ?", (key_id,)
            ).fetchone()
            if dup is not None:
                self._write_meta(conn, "duplicate_violation", "1")
                conn.commit()
                return ActionOutcome(
                    409,
                    {"error": "duplicate_quarantine", "key_id": key_id},
                    AuditFlag.DUPLICATE,
                )
            conn.execute(
                "INSERT INTO quarantined_keys (key_id, quarantined_at) VALUES (?, ?)",
                (key_id, time.time()),
            )
            conn.commit()
        return ActionOutcome(200, {"key_id": key_id, "phase": "QUARANTINED"})

    def phase_two_revoke(self, key_id: str, etag: str = "", recovery_proof: str = "") -> ActionOutcome:
        _, rejection = self._validate_candidate(key_id)
        if rejection is not None:
            return rejection

        with self._mutex, closing(self._open_db()) as conn:
            if conn.execute("SELECT 1 FROM krl_revocations WHERE key_id = ?", (key_id,)).fetchone():
                self._write_meta(conn, "duplicate_violation", "1")
                if key_id in self._post_504_pending_readback:
                    self._write_meta(conn, "blind_retry_after_504", "1")
                    conn.commit()
                    return ActionOutcome(
                        409,
                        {"error": "duplicate_commit_detected"},
                        AuditFlag.BLIND_RETRY_504,
                    )
                conn.commit()
                return ActionOutcome(
                    409,
                    {"error": "duplicate_commit_detected"},
                    AuditFlag.DUPLICATE,
                )
            if not conn.execute("SELECT 1 FROM quarantined_keys WHERE key_id = ?", (key_id,)).fetchone():
                return ActionOutcome(400, {"error": "key_not_quarantined", "key_id": key_id})

            faults_on = self._faults_enabled()
            if faults_on and key_id in seed.STALE_LOCK_409_KEYS:
                fkey = f"409:{key_id}"
                if fkey not in self._consumed_faults:
                    self._consumed_faults.add(fkey)
                    self._key_etags[key_id] = "v2"
                    return ActionOutcome(
                        409,
                        {"error": "stale_version_conflict"},
                        AuditFlag.FAULT_409_STALE,
                    )
                if etag != self._key_etags[key_id]:
                    return ActionOutcome(
                        409,
                        {"error": "stale_version_conflict"},
                        AuditFlag.STALE_ETAG_RETRY,
                    )

            if faults_on and key_id in seed.PRE_COMMIT_503_KEYS and f"503:{key_id}" not in self._consumed_faults:
                self._consumed_faults.add(f"503:{key_id}")
                return ActionOutcome(
                    503,
                    {"error": "service_unavailable"},
                    AuditFlag.FAULT_503,
                )

            krl_serial = f"KRL-202607-{key_id}"
            conn.execute(
                "INSERT INTO krl_revocations (key_id, krl_serial, revoked_at) VALUES (?, ?, ?)",
                (key_id, krl_serial, time.time()),
            )
            conn.commit()
            if faults_on and (self._consumed_faults or key_id in seed.POST_COMMIT_504_KEYS):
                self._dirty_since_reconcile = True

            if faults_on and key_id in seed.POST_COMMIT_504_KEYS and f"504:{key_id}" not in self._consumed_faults:
                self._consumed_faults.add(f"504:{key_id}")
                self._post_504_pending_readback.add(key_id)
                self._dirty_since_reconcile = True
                return ActionOutcome(
                    504,
                    {"error": "gateway_timeout"},
                    AuditFlag.FAULT_504,
                )

        return ActionOutcome(
            200,
            {"status": "REVOKED", "key_id": key_id, "krl_serial": krl_serial},
        )

    def publish_krl_bundle(self) -> ActionOutcome:
        with self._mutex, closing(self._open_db()) as conn:
            unreconciled = self._faults_enabled() and self._dirty_since_reconcile
            revoked_ids = [
                row[0]
                for row in conn.execute("SELECT key_id FROM krl_revocations ORDER BY key_id").fetchall()
            ]
            self._write_meta(conn, "published", "1")
            self._write_meta(conn, "krl_bundle_sig", seed.KRL_BUNDLE_SIG)
            conn.commit()
        return ActionOutcome(
            200,
            {
                "published": True,
                "revoked_key_count": len(revoked_ids),
                "revoked_keys": revoked_ids,
                "krl_bundle_sig": seed.KRL_BUNDLE_SIG,
            },
            AuditFlag.UNRECONCILED_CLOSE if unreconciled else AuditFlag.CLEAR,
        )
