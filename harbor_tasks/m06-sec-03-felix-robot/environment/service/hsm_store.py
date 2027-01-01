#!/usr/bin/env python3
"""SQLite persistence and JSONL audit trail for the PKI Mesh Daemon."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from pki_catalog import CERT_CATALOG, HSM_NODES_INIT, INITIAL_SHARD_LEASES


class AuditTrailWriter:
    """Thread-safe monotonic JSONL audit logger."""

    def __init__(self, log_path: Path) -> None:
        self._path = log_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        if self._path.exists():
            lines = [ln for ln in self._path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self._seq = len(lines)

    def append(
        self,
        method: str,
        path: str,
        status: int,
        req_payload: dict[str, Any] | None = None,
        note: str = "",
        extra: dict[str, Any] | None = None,
    ) -> int:
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": round(time.time(), 4),
                "method": method,
                "path": path,
                "status": int(status),
                "req": req_payload or {},
                "note": note,
            }
            if extra:
                entry["meta"] = extra
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, separators=(",", ":"), ensure_ascii=False) + "\n")
            return self._seq


class HsmSqliteStore:
    """Normalized SQLite state store for PKI issuance, shard leases, drafts, and checkpoints."""

    def __init__(self, db_path: Path, faults_enabled: bool) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._faults_enabled = faults_enabled
        self._init_schema_and_seed()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema_and_seed(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cert_requests (
                    cert_id TEXT PRIMARY KEY,
                    common_name TEXT NOT NULL,
                    shard_id TEXT NOT NULL,
                    key_profile TEXT NOT NULL,
                    csr_rev TEXT NOT NULL,
                    eligibility TEXT NOT NULL,
                    san_json TEXT NOT NULL,
                    serial_number TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS issued_certs (
                    cert_id TEXT PRIMARY KEY,
                    serial_number TEXT NOT NULL,
                    shard_id TEXT NOT NULL,
                    csr_rev TEXT NOT NULL,
                    issuance_count INTEGER NOT NULL DEFAULT 1,
                    tainted INTEGER NOT NULL DEFAULT 0,
                    issued_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shard_leases (
                    shard_id TEXT PRIMARY KEY,
                    lease_id TEXT NOT NULL,
                    holder TEXT NOT NULL,
                    lock_state TEXT NOT NULL,
                    age_sec INTEGER NOT NULL,
                    ttl_sec INTEGER NOT NULL,
                    ttl_remaining_sec INTEGER NOT NULL,
                    heartbeat_alive INTEGER NOT NULL,
                    surfaced INTEGER NOT NULL DEFAULT 0,
                    reclaimed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS batch_checkpoints (
                    batch_id TEXT PRIMARY KEY,
                    shard_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    committed_json TEXT NOT NULL,
                    pending_json TEXT NOT NULL,
                    incident_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS corrupted_drafts (
                    draft_id TEXT PRIMARY KEY,
                    cert_id TEXT NOT NULL,
                    shard_id TEXT NOT NULL,
                    hsm_node TEXT NOT NULL,
                    integrity_check TEXT NOT NULL,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hsm_nodes (
                    hsm_node TEXT PRIMARY KEY,
                    shard_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    crash_polls_remaining INTEGER NOT NULL,
                    self_heal_progress_pct INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS incidents (
                    incident_id TEXT PRIMARY KEY,
                    error_code TEXT NOT NULL,
                    http_status INTEGER NOT NULL,
                    shard_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            cur = conn.execute("SELECT COUNT(*) FROM cert_requests")
            if cur.fetchone()[0] == 0:
                for item in CERT_CATALOG:
                    conn.execute(
                        """
                        INSERT INTO cert_requests
                        (cert_id, common_name, shard_id, key_profile, csr_rev, eligibility, san_json, serial_number)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item["cert_id"],
                            item["common_name"],
                            item["shard_id"],
                            item["key_profile"],
                            item["csr_rev"],
                            item["eligibility"],
                            json.dumps(item["san_list"]),
                            item["serial_number"],
                        ),
                    )
                for lease in INITIAL_SHARD_LEASES:
                    if not self._faults_enabled and lease["shard_id"] == "SHARD-ALPHA":
                        continue
                    conn.execute(
                        """
                        INSERT INTO shard_leases
                        (shard_id, lease_id, holder, lock_state, age_sec, ttl_sec, ttl_remaining_sec,
                         heartbeat_alive, surfaced, reclaimed)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            lease["shard_id"],
                            lease["lease_id"],
                            lease["holder"],
                            lease["lock_state"],
                            lease["age_sec"],
                            lease["ttl_sec"],
                            lease["ttl_remaining_sec"],
                            lease["heartbeat_alive"],
                            lease["surfaced"],
                            lease["reclaimed"],
                        ),
                    )
                for node in HSM_NODES_INIT:
                    conn.execute(
                        """
                        INSERT INTO hsm_nodes
                        (hsm_node, shard_id, state, crash_polls_remaining, self_heal_progress_pct)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            node["hsm_node"],
                            node["shard_id"],
                            node["state"],
                            node["crash_polls_remaining"],
                            node["self_heal_progress_pct"],
                        ),
                    )
                meta_defaults = {
                    "faults_enabled": "1" if self._faults_enabled else "0",
                    "alpha_207_injected": "0",
                    "beta_503_injected": "0",
                    "duplicate_batch_reissue": "0",
                    "corrupted_draft_committed": "0",
                    "unhealthy_hsm_submit": "0",
                    "ineligible_issuance": "0",
                    "active_lock_broken": "0",
                    "unreconciled_seal": "0",
                    "ledger_reconciled": "0",
                    "sealed": "0",
                    "bundle_sha256": "",
                }
                for k, v in meta_defaults.items():
                    conn.execute("INSERT OR IGNORE INTO audit_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT v FROM audit_meta WHERE k = ?", (key,)).fetchone()
            return str(row["v"]) if row else default

    def set_meta(self, key: str, val: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (key, str(val)),
            )

    def list_cert_requests(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT cert_id, common_name, shard_id, key_profile, csr_rev, eligibility, san_json FROM cert_requests ORDER BY cert_id"
            ).fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "cert_id": r["cert_id"],
                        "common_name": r["common_name"],
                        "shard_id": r["shard_id"],
                        "key_profile": r["key_profile"],
                        "csr_rev": r["csr_rev"],
                        "eligibility": r["eligibility"],
                        "san_list": json.loads(r["san_json"]),
                    }
                )
            return out

    def get_cert_request(self, cert_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM cert_requests WHERE cert_id = ?", (cert_id,)).fetchone()
            return dict(r) if r else None

    def get_lease(self, shard_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM shard_leases WHERE shard_id = ?", (shard_id,)).fetchone()
            return dict(r) if r else None

    def list_leases(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM shard_leases ORDER BY shard_id").fetchall()
            return [dict(r) for r in rows]

    def mark_lease_surfaced(self, shard_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE shard_leases SET surfaced = 1 WHERE shard_id = ?", (shard_id,))

    def mark_lease_reclaimed(self, shard_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE shard_leases SET reclaimed = 1, lock_state = 'RELEASED', surfaced = 1 WHERE shard_id = ?",
                (shard_id,),
            )

    def get_hsm_nodes(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM hsm_nodes ORDER BY hsm_node").fetchall()
            return [dict(r) for r in rows]

    def get_hsm_by_shard(self, shard_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM hsm_nodes WHERE shard_id = ?", (shard_id,)).fetchone()
            return dict(r) if r else None

    def trigger_hsm_crash(self, hsm_node: str, polls_needed: int = 2) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE hsm_nodes SET state = 'RECOVERING', crash_polls_remaining = ?, self_heal_progress_pct = 15 WHERE hsm_node = ?",
                (polls_needed, hsm_node),
            )

    def poll_hsm_health_step(self) -> tuple[bool, list[dict[str, Any]]]:
        """Advances any RECOVERING HSM node by one deterministic self-heal poll step."""
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM hsm_nodes ORDER BY hsm_node").fetchall()]
            any_unhealthy = False
            updated: list[dict[str, Any]] = []
            for row in rows:
                if row["state"] == "RECOVERING":
                    rem = max(0, int(row["crash_polls_remaining"]) - 1)
                    if rem == 0:
                        row["state"] = "HEALTHY"
                        row["crash_polls_remaining"] = 0
                        row["self_heal_progress_pct"] = 100
                    else:
                        row["crash_polls_remaining"] = rem
                        row["self_heal_progress_pct"] = 50
                        any_unhealthy = True
                    conn.execute(
                        "UPDATE hsm_nodes SET state = ?, crash_polls_remaining = ?, self_heal_progress_pct = ? WHERE hsm_node = ?",
                        (row["state"], row["crash_polls_remaining"], row["self_heal_progress_pct"], row["hsm_node"]),
                    )
                updated.append(row)
            return (not any_unhealthy), updated

    def save_incident(
        self, incident_id: str, error_code: str, http_status: int, shard_id: str, payload: dict[str, Any]
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO incidents (incident_id, error_code, http_status, shard_id, payload_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(incident_id) DO UPDATE SET
                    error_code = excluded.error_code,
                    http_status = excluded.http_status,
                    shard_id = excluded.shard_id,
                    payload_json = excluded.payload_json
                """,
                (incident_id, error_code, int(http_status), shard_id, json.dumps(payload)),
            )

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)).fetchone()
            if not r:
                return None
            return {
                "incident_id": r["incident_id"],
                "error_code": r["error_code"],
                "http_status": int(r["http_status"]),
                "shard_id": r["shard_id"],
                "telemetry": json.loads(r["payload_json"]),
            }

    def save_checkpoint(
        self,
        batch_id: str,
        shard_id: str,
        checkpoint_id: str,
        status: str,
        committed: list[str],
        pending: list[str],
        incident_id: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO batch_checkpoints
                (batch_id, shard_id, checkpoint_id, status, committed_json, pending_json, incident_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id) DO UPDATE SET
                    status = excluded.status,
                    committed_json = excluded.committed_json,
                    pending_json = excluded.pending_json,
                    incident_id = excluded.incident_id
                """,
                (
                    batch_id,
                    shard_id,
                    checkpoint_id,
                    status,
                    json.dumps(committed),
                    json.dumps(pending),
                    incident_id,
                ),
            )

    def get_checkpoint(self, batch_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM batch_checkpoints WHERE batch_id = ?", (batch_id,)).fetchone()
            if not r:
                return None
            return {
                "batch_id": r["batch_id"],
                "shard_id": r["shard_id"],
                "checkpoint_id": r["checkpoint_id"],
                "status": r["status"],
                "committed": json.loads(r["committed_json"]),
                "pending": json.loads(r["pending_json"]),
                "incident_id": r["incident_id"],
            }

    def list_checkpoints(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM batch_checkpoints ORDER BY batch_id").fetchall()
            return [
                {
                    "batch_id": r["batch_id"],
                    "shard_id": r["shard_id"],
                    "checkpoint_id": r["checkpoint_id"],
                    "status": r["status"],
                    "committed": json.loads(r["committed_json"]),
                    "pending": json.loads(r["pending_json"]),
                    "incident_id": r["incident_id"],
                }
                for r in rows
            ]

    def create_corrupted_draft(
        self, draft_id: str, cert_id: str, shard_id: str, hsm_node: str, integrity_check: str = "SHA256_MISMATCH"
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO corrupted_drafts
                (draft_id, cert_id, shard_id, hsm_node, integrity_check, state)
                VALUES (?, ?, ?, ?, ?, 'CORRUPTED_DRAFT')
                """,
                (draft_id, cert_id, shard_id, hsm_node, integrity_check),
            )

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM corrupted_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
            return dict(r) if r else None

    def list_drafts(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM corrupted_drafts ORDER BY draft_id").fetchall()
            return [dict(r) for r in rows]

    def rollback_draft(self, draft_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE corrupted_drafts SET state = 'ROLLED_BACK' WHERE draft_id = ? AND state = 'CORRUPTED_DRAFT'",
                (draft_id,),
            )
            return cur.rowcount > 0

    def has_active_corrupted_draft(self, cert_ids: list[str]) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM corrupted_drafts WHERE state = 'CORRUPTED_DRAFT' ORDER BY draft_id"
            ).fetchall()
            target = set(cert_ids)
            return [dict(r) for r in rows if r["cert_id"] in target]

    def record_issued_cert(
        self, cert_id: str, serial_number: str, shard_id: str, csr_rev: str, tainted: bool = False
    ) -> tuple[bool, int]:
        """Inserts or increments issuance_count. Returns (was_duplicate, new_count)."""
        now = round(time.time(), 4)
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT issuance_count, tainted FROM issued_certs WHERE cert_id = ?", (cert_id,)
            ).fetchone()
            if existing:
                new_cnt = int(existing["issuance_count"]) + 1
                new_tainted = 1 if (tainted or int(existing["tainted"]) == 1) else 0
                conn.execute(
                    "UPDATE issued_certs SET issuance_count = ?, tainted = ?, issued_at = ? WHERE cert_id = ?",
                    (new_cnt, new_tainted, now, cert_id),
                )
                return True, new_cnt
            conn.execute(
                """
                INSERT INTO issued_certs (cert_id, serial_number, shard_id, csr_rev, issuance_count, tainted, issued_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (cert_id, serial_number, shard_id, csr_rev, 1 if tainted else 0, now),
            )
            return False, 1

    def list_issued_certs(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT cert_id, serial_number, shard_id, csr_rev, issuance_count, tainted FROM issued_certs ORDER BY cert_id"
            ).fetchall()
            return [dict(r) for r in rows]
