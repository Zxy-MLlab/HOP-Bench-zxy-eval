#!/usr/bin/env python3
"""SQLite repository and audit journal for m06-sec-18-kindness-7."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Any

import adm_seed as seed


DDL_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS cluster_policies ("
    "policy_id TEXT PRIMARY KEY, "
    "policy_name TEXT NOT NULL, "
    "validation_status TEXT NOT NULL, "
    "rule_count INTEGER NOT NULL, "
    "namespace_scope TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS prepared_policies ("
    "policy_id TEXT PRIMARY KEY, "
    "prepared_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS pushed_policies ("
    "policy_id TEXT PRIMARY KEY, "
    "revision_hash TEXT NOT NULL, "
    "rule_count INTEGER NOT NULL, "
    "pushed_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rollout_meta ("
    "k TEXT PRIMARY KEY, "
    "v TEXT NOT NULL)",
)

INITIAL_METADATA = (
    ("cluster_mesh", seed.CLUSTER_MESH),
    ("locked", "0"),
    ("rollout_lock_token", ""),
    ("duplicate_violation", "0"),
    ("ineligible_violation", "0"),
)


class AuditJournal:
    """Append-only JSONL audit writer for admission policy RPC calls."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._file_path = log_dir / "adm_2pc_audit.jsonl"
        self._sequence = 0

    def append(
        self,
        verb: str,
        route: str,
        status_code: int,
        req_payload: dict[str, Any] | None,
        note: str = "",
    ) -> None:
        self._sequence += 1
        record = {
            "seq": self._sequence,
            "ts": round(time.time(), 3),
            "method": verb,
            "path": route,
            "status": status_code,
            "req": req_payload,
            "note": note,
        }
        line = json.dumps(record) + "\n"
        with self._file_path.open("a", encoding="utf-8") as fh:
            fh.write(line)


class AdmissionPolicyRepo:
    """SQLite persistence layer for two-phase Kubernetes admission policy pushes."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_file = str(db_path)
        self.journal = AuditJournal(log_dir)
        self._faults_consumed: set[str] = set()
        self._policy_index: dict[str, dict[str, Any]] = {
            entry["policy_id"]: entry for entry in seed.POLICIES
        }
        self._initialize_tables()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_file)
        conn.row_factory = sqlite3.Row
        return conn

    def _initialize_tables(self) -> None:
        conn = self._connect()
        try:
            for stmt in DDL_STATEMENTS:
                conn.execute(stmt)
            for pol in seed.POLICIES:
                conn.execute(
                    "INSERT OR IGNORE INTO cluster_policies "
                    "(policy_id, policy_name, validation_status, rule_count, namespace_scope) "
                    "VALUES (:policy_id, :policy_name, :validation_status, :rule_count, :namespace_scope)",
                    pol,
                )
            for meta_key, meta_val in INITIAL_METADATA:
                conn.execute(
                    "INSERT OR IGNORE INTO rollout_meta (k, v) VALUES (?, ?)",
                    (meta_key, meta_val),
                )
            conn.commit()
        finally:
            conn.close()

    def get_policy(self, policy_id: str) -> dict[str, Any] | None:
        return self._policy_index.get(policy_id)

    def mark_meta(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()

    def fetch_push_ledger(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT policy_id, revision_hash, rule_count "
                "FROM pushed_policies ORDER BY policy_id"
            ).fetchall()
            return [
                {
                    "policy_id": r["policy_id"],
                    "revision_hash": r["revision_hash"],
                    "rule_count": r["rule_count"],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def fetch_enforcement_summary(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT policy_id, rule_count FROM pushed_policies ORDER BY policy_id"
            ).fetchall()
            enforced_ids = [r["policy_id"] for r in rows]
            rule_total = sum(int(r["rule_count"]) for r in rows)
            sync_state = "IN_SYNC" if len(enforced_ids) == 6 else "PARTIAL"
            return {
                "enforced_policies": enforced_ids,
                "enforced_rule_count": rule_total,
                "webhook_sync": sync_state,
            }
        finally:
            conn.close()

    def try_prepare(self, policy_id: str) -> str:
        conn = self._connect()
        try:
            found = conn.execute(
                "SELECT 1 FROM prepared_policies WHERE policy_id = ?",
                (policy_id,),
            ).fetchone()
            if found is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)",
                    ("duplicate_violation", "1"),
                )
                conn.commit()
                return "DUPLICATE"
            conn.execute(
                "INSERT INTO prepared_policies (policy_id, prepared_at) VALUES (?, ?)",
                (policy_id, time.time()),
            )
            conn.commit()
            return "PREPARED"
        finally:
            conn.close()

    def inspect_push_preconditions(self, policy_id: str) -> str:
        conn = self._connect()
        try:
            if conn.execute(
                "SELECT 1 FROM pushed_policies WHERE policy_id = ?",
                (policy_id,),
            ).fetchone():
                conn.execute(
                    "INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)",
                    ("duplicate_violation", "1"),
                )
                conn.commit()
                return "ALREADY_PUSHED"
            if not conn.execute(
                "SELECT 1 FROM prepared_policies WHERE policy_id = ?",
                (policy_id,),
            ).fetchone():
                return "NOT_PREPARED"
            return "READY"
        finally:
            conn.close()

    def trigger_pre_commit_fault(self, policy_id: str) -> bool:
        if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
            return False
        if policy_id == seed.PRE_COMMIT_503_POLICY and policy_id not in self._faults_consumed:
            self._faults_consumed.add(policy_id)
            return True
        return False

    def trigger_post_commit_fault(self, policy_id: str) -> bool:
        if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
            return False
        if policy_id == seed.POST_COMMIT_504_POLICY and policy_id not in self._faults_consumed:
            self._faults_consumed.add(policy_id)
            return True
        return False

    def commit_policy_push(self, policy_id: str, rule_count: int) -> str:
        rev_hash = f"ADM-REV-{policy_id}-R18"
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO pushed_policies (policy_id, revision_hash, rule_count, pushed_at) "
                "VALUES (?, ?, ?, ?)",
                (policy_id, rev_hash, rule_count, time.time()),
            )
            conn.commit()
            return rev_hash
        finally:
            conn.close()

    def finalize_rollout_lock(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT policy_id, rule_count FROM pushed_policies ORDER BY policy_id"
            ).fetchall()
            pushed_ids = [r["policy_id"] for r in rows]
            total_rules = sum(int(r["rule_count"]) for r in rows)
            conn.execute(
                "INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)",
                ("locked", "1"),
            )
            conn.execute(
                "INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)",
                ("rollout_lock_token", seed.ROLLOUT_LOCK_TOKEN),
            )
            conn.commit()
            return {
                "locked": True,
                "pushed_count": len(pushed_ids),
                "pushed_policies": pushed_ids,
                "total_rules_enforced": total_rules,
                "rollout_lock_token": seed.ROLLOUT_LOCK_TOKEN,
            }
        finally:
            conn.close()
