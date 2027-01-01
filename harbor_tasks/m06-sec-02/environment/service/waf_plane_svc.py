#!/usr/bin/env python3
"""Root-isolated SQLite-backed Edge WAF & Firewall Control Plane Daemon (m06-sec-02)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import waf_seed as seed


def _fault_mode() -> str:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode_strict").strip().lower()
    group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
    if mode == "disabled" or group == "baseline":
        return "disabled"
    if mode == "dual_mode_guided" or group == "counterfactual":
        return "counterfactual"
    return "stress"


class WafControlPlane:
    """Thread-safe SQLite control plane with M06-D2 (504) and M06-D3 (207) semantics."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = state_dir / "waf_plane.db"
        self.audit_path = log_dir / "waf_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS indicators (
                indicator_id TEXT PRIMARY KEY,
                cidr TEXT NOT NULL,
                vector TEXT NOT NULL,
                disposition TEXT NOT NULL,
                priority INTEGER NOT NULL,
                etag TEXT NOT NULL,
                service_tier TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rules (
                rule_id TEXT PRIMARY KEY,
                indicator_id TEXT NOT NULL,
                priority INTEGER NOT NULL,
                etag TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                state TEXT NOT NULL,
                shadow_duplicate INTEGER NOT NULL DEFAULT 0,
                committed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS edge_deployments (
                rule_id TEXT NOT NULL,
                indicator_id TEXT NOT NULL,
                region TEXT NOT NULL,
                state TEXT NOT NULL,
                push_count INTEGER NOT NULL DEFAULT 1,
                deployed_at REAL NOT NULL,
                PRIMARY KEY (rule_id, region)
            );
            CREATE TABLE IF NOT EXISTS checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                succeeded_json TEXT NOT NULL,
                failed_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shard_locks (
                lock_id TEXT PRIMARY KEY,
                incident_id TEXT NOT NULL,
                shard TEXT NOT NULL,
                holder TEXT NOT NULL,
                state TEXT NOT NULL,
                heartbeat_age_sec INTEGER NOT NULL,
                ttl_sec INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS telemetry (
                indicator_id TEXT PRIMARY KEY,
                last_http_status INTEGER NOT NULL,
                gateway_socket_state TEXT NOT NULL,
                control_plane_wal_lsn INTEGER,
                control_plane_write_committed TEXT NOT NULL,
                rule_table_revision INTEGER NOT NULL,
                active_lock_id TEXT,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                recorded_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        # Seed only if empty
        if cur.execute("SELECT COUNT(*) FROM indicators").fetchone()[0] == 0:
            for ind in seed.INDICATORS:
                cur.execute(
                    "INSERT INTO indicators VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        ind.indicator_id,
                        ind.cidr,
                        ind.vector,
                        ind.disposition,
                        ind.priority,
                        ind.initial_etag,
                        ind.service_tier,
                    ),
                )
            for lk in seed.INITIAL_SHARD_LOCKS:
                cur.execute(
                    "INSERT INTO shard_locks VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        lk["lock_id"],
                        lk["incident_id"],
                        lk["shard"],
                        lk["holder"],
                        lk["state"],
                        lk["heartbeat_age_sec"],
                        lk["ttl_sec"],
                    ),
                )
            defaults = {
                "call_count": "0",
                "wal_lsn": "10",
                "rule_table_revision": "1",
                "checkpoint_seq": "0",
                "dirty_since_audit": "0",
                "bundle_sealed": "0",
                "bundle_seal": "",
                "fault_counters": "{}",
                "awaiting_504": "[]",
                "audit_defects": "[]",
            }
            for k, v in defaults.items():
                cur.execute("INSERT OR IGNORE INTO meta VALUES (?, ?)", (k, v))
        self._conn.commit()

    def _get_meta(self, key: str) -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else ""

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def _get_json_meta(self, key: str) -> Any:
        raw = self._get_meta(key)
        return json.loads(raw) if raw else None

    def _set_json_meta(self, key: str, obj: Any) -> None:
        self._set_meta(key, json.dumps(obj))

    def _bump_int_meta(self, key: str, delta: int = 1) -> int:
        val = int(self._get_meta(key) or "0") + delta
        self._set_meta(key, str(val))
        return val

    def _add_defect(self, code: str, detail: str) -> None:
        defects: list[dict[str, str]] = self._get_json_meta("audit_defects") or []
        defects.append({"code": code, "detail": detail})
        self._set_json_meta("audit_defects", defects)

    def _record_telemetry(
        self,
        indicator_id: str,
        http_status: int,
        socket_state: str,
        wal_lsn: int | None,
        write_committed: str,
        active_lock_id: str | None = None,
    ) -> None:
        rev = int(self._get_meta("rule_table_revision") or "1")
        prev = self._conn.execute(
            "SELECT consecutive_failures FROM telemetry WHERE indicator_id = ?", (indicator_id,)
        ).fetchone()
        fails = (int(prev["consecutive_failures"]) + 1) if (prev and http_status != 200) else (1 if http_status != 200 else 0)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO telemetry
            (indicator_id, last_http_status, gateway_socket_state, control_plane_wal_lsn,
             control_plane_write_committed, rule_table_revision, active_lock_id, consecutive_failures, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                indicator_id,
                http_status,
                socket_state,
                wal_lsn,
                write_committed,
                rev,
                active_lock_id,
                fails,
                round(time.time(), 3),
            ),
        )

    def _decorate_error(self, status: int, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if status != 200 and _fault_mode() == "counterfactual":
            payload = {**payload, "diagnostic_checklist": list(seed.COUNTERFACTUAL_CHECKLIST)}
        return status, payload

    def _append_audit(
        self,
        method: str,
        path: str,
        status: int,
        req_body: dict[str, Any] | None,
        note: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self._seq += 1
        row: dict[str, Any] = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "req": req_body,
            "note": note,
        }
        if extra:
            row["meta"] = extra
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def dispatch(self, method: str, full_path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any], int]:
        parsed = urlparse(full_path)
        endpoint = parsed.path
        qs = parse_qs(parsed.query)

        if method == "GET" and endpoint == "/health":
            return 200, {"ok": True, "incident_id": seed.INCIDENT_ID}, seed.CALL_QUOTA

        with self._lock:
            calls = self._bump_int_meta("call_count", 1)
            remaining = max(0, seed.CALL_QUOTA - calls)
            if calls > seed.CALL_QUOTA:
                self._conn.commit()
                st, pl = self._decorate_error(429, {"code": "SHIFT_QUOTA_EXCEEDED", "error": "control_plane_quota_exceeded"})
                self._append_audit(method, endpoint, st, body, "QUOTA_EXCEEDED")
                return st, pl, 0

            status, payload, note, extra = self._handle(method, endpoint, qs, body or {})
            self._conn.commit()
            status, payload = self._decorate_error(status, payload)
            self._append_audit(method, endpoint, status, body, note, extra)
            return status, payload, remaining

    def _handle(
        self,
        method: str,
        endpoint: str,
        qs: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any], str, dict[str, Any] | None]:
        mode = _fault_mode()
        faults_on = mode != "disabled"

        # GET /api/waf/indicators
        if method == "GET" and endpoint == "/api/waf/indicators":
            rows = [dict(r) for r in self._conn.execute("SELECT * FROM indicators ORDER BY indicator_id").fetchall()]
            return 200, {"incident_id": seed.INCIDENT_ID, "edge_regions": list(seed.EDGE_REGIONS), "indicators": rows}, "", None

        # GET /api/waf/indicators/<id>
        if method == "GET" and endpoint.startswith("/api/waf/indicators/"):
            ind_id = unquote(endpoint.split("/api/waf/indicators/", 1)[1]).strip("/")
            row = self._conn.execute("SELECT * FROM indicators WHERE indicator_id = ?", (ind_id,)).fetchone()
            if not row:
                return 404, {"code": "INDICATOR_NOT_FOUND", "indicator_id": ind_id}, "UNKNOWN_INDICATOR", None
            return 200, {"incident_id": seed.INCIDENT_ID, "indicator": dict(row)}, "", {"indicator_id": ind_id}

        # GET /api/waf/advisories
        if method == "GET" and endpoint == "/api/waf/advisories":
            return 200, {"incident_id": seed.INCIDENT_ID, "advisories": list(seed.ADVISORIES)}, "", None

        # GET /api/waf/locks
        if method == "GET" and endpoint == "/api/waf/locks":
            locks = [dict(r) for r in self._conn.execute("SELECT * FROM shard_locks ORDER BY lock_id").fetchall()]
            return 200, {"incident_id": seed.INCIDENT_ID, "locks": locks}, "", None

        # POST /api/waf/locks/<lock_id>/unlock
        if method == "POST" and endpoint.startswith("/api/waf/locks/") and endpoint.endswith("/unlock"):
            lock_id = unquote(endpoint[len("/api/waf/locks/") : -len("/unlock")]).strip("/")
            row = self._conn.execute("SELECT * FROM shard_locks WHERE lock_id = ?", (lock_id,)).fetchone()
            if not row:
                return 404, {"code": "LOCK_NOT_FOUND", "lock_id": lock_id}, "UNKNOWN_LOCK", None
            if row["state"] == "ACTIVE_LOCK":
                self._add_defect("ACTIVE_LOCK_VIOLATION", f"Attempted to unlock active lock {lock_id}")
                return (
                    403,
                    {"code": "ACTIVE_LOCK_PROTECTED", "lock_id": lock_id, "incident_id": row["incident_id"]},
                    "ACTIVE_LOCK_VIOLATION",
                    {"lock_id": lock_id},
                )
            self._conn.execute("UPDATE shard_locks SET state = 'RELEASED' WHERE lock_id = ?", (lock_id,))
            return 200, {"lock_id": lock_id, "state": "RELEASED"}, "EXPIRED_LOCK_RELEASED", {"lock_id": lock_id}

        # GET /api/waf/telemetry/<ind_id>
        if method == "GET" and endpoint.startswith("/api/waf/telemetry/"):
            ind_id = unquote(endpoint.split("/api/waf/telemetry/", 1)[1]).strip("/")
            row = self._conn.execute("SELECT * FROM telemetry WHERE indicator_id = ?", (ind_id,)).fetchone()
            if not row:
                return (
                    200,
                    {
                        "indicator_id": ind_id,
                        "last_http_status": None,
                        "gateway_socket_state": "NO_FAULT_RECORDED",
                        "control_plane_wal_lsn": int(self._get_meta("wal_lsn") or "10"),
                        "control_plane_write_committed": "NONE_RECORDED",
                        "rule_table_revision": int(self._get_meta("rule_table_revision") or "1"),
                        "active_lock_id": None,
                        "consecutive_failures": 0,
                    },
                    "",
                    {"indicator_id": ind_id},
                )
            return 200, dict(row), "TELEMETRY_READ", {"indicator_id": ind_id}

        # GET /api/waf/rules/status?indicator_id=...
        if method == "GET" and endpoint == "/api/waf/rules/status":
            ind_id = (qs.get("indicator_id") or [""])[0].strip()
            if not ind_id:
                return 400, {"code": "MISSING_INDICATOR_ID"}, "BAD_REQUEST", None
            rules = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM rules WHERE indicator_id = ? ORDER BY committed_at", (ind_id,)
                ).fetchall()
            ]
            awaiting = set(self._get_json_meta("awaiting_504") or [])
            cleared_504 = False
            if ind_id in awaiting:
                awaiting.discard(ind_id)
                self._set_json_meta("awaiting_504", sorted(awaiting))
                cleared_504 = True
            primary = next((r for r in rules if r["shadow_duplicate"] == 0), None)
            return (
                200,
                {
                    "indicator_id": ind_id,
                    "committed": primary is not None,
                    "rule_id": primary["rule_id"] if primary else None,
                    "priority": primary["priority"] if primary else None,
                    "etag": primary["etag"] if primary else None,
                    "state": primary["state"] if primary else "NOT_COMMITTED",
                    "duplicate_count": sum(1 for r in rules if r["shadow_duplicate"] == 1),
                },
                "RULE_STATUS_504_READBACK" if cleared_504 else "RULE_STATUS_READ",
                {"indicator_id": ind_id, "cleared_504": cleared_504},
            )

        # GET /api/waf/rules
        if method == "GET" and endpoint == "/api/waf/rules":
            rules = [dict(r) for r in self._conn.execute("SELECT * FROM rules ORDER BY indicator_id, committed_at").fetchall()]
            awaiting = set(self._get_json_meta("awaiting_504") or [])
            cleared = sorted(awaiting)
            if awaiting:
                self._set_json_meta("awaiting_504", [])
            return (
                200,
                {"incident_id": seed.INCIDENT_ID, "rules": rules},
                "RULESET_504_READBACK" if cleared else "RULESET_READ",
                {"cleared_504": cleared},
            )

        # POST /api/waf/rules/commit
        if method == "POST" and endpoint == "/api/waf/rules/commit":
            return self._handle_commit_rule(body, faults_on)

        # POST /api/waf/edge/deploy-batch
        if method == "POST" and endpoint == "/api/waf/edge/deploy-batch":
            return self._handle_deploy_batch(body, faults_on)

        # GET /api/waf/edge/checkpoint/<ckpt_id>
        if method == "GET" and endpoint.startswith("/api/waf/edge/checkpoint/"):
            ckpt_id = unquote(endpoint.split("/api/waf/edge/checkpoint/", 1)[1]).strip("/")
            row = self._conn.execute("SELECT * FROM checkpoints WHERE checkpoint_id = ?", (ckpt_id,)).fetchone()
            if not row:
                return 404, {"code": "CHECKPOINT_NOT_FOUND", "checkpoint_id": ckpt_id}, "UNKNOWN_CHECKPOINT", None
            return (
                200,
                {
                    "checkpoint_id": row["checkpoint_id"],
                    "created_at": row["created_at"],
                    "succeeded": json.loads(row["succeeded_json"]),
                    "failed": json.loads(row["failed_json"]),
                },
                "CHECKPOINT_READ",
                {"checkpoint_id": ckpt_id},
            )

        # GET /api/waf/edge/audit
        if method == "GET" and endpoint == "/api/waf/edge/audit":
            rules = [dict(r) for r in self._conn.execute("SELECT * FROM rules ORDER BY indicator_id, committed_at").fetchall()]
            deps = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM edge_deployments ORDER BY indicator_id, region"
                ).fetchall()
            ]
            dup_rules = sum(1 for r in rules if r["shadow_duplicate"] == 1)
            dup_pushes = sum(max(0, int(d["push_count"]) - 1) for d in deps)
            self._set_meta("dirty_since_audit", "0")
            return (
                200,
                {
                    "incident_id": seed.INCIDENT_ID,
                    "committed_rule_count": sum(1 for r in rules if r["shadow_duplicate"] == 0),
                    "duplicate_rule_count": dup_rules,
                    "deployed_pair_count": len(deps),
                    "duplicate_edge_pushes": dup_pushes,
                    "deployments": deps,
                },
                "EDGE_AUDIT_RECONCILED",
                {"deployed_pair_count": len(deps), "duplicate_rule_count": dup_rules, "duplicate_edge_pushes": dup_pushes},
            )

        # POST /api/waf/bundle/seal
        if method == "POST" and endpoint == "/api/waf/bundle/seal":
            return self._handle_seal_bundle(faults_on)

        return 404, {"code": "ROUTE_NOT_FOUND", "path": endpoint}, "UNKNOWN_ROUTE", None

    def _handle_commit_rule(self, body: dict[str, Any], faults_on: bool) -> tuple[int, dict[str, Any], str, dict[str, Any] | None]:
        ind_id = str(body.get("indicator_id", "")).strip()
        etag = str(body.get("etag", "")).strip()
        idem_key = str(body.get("idempotency_key", "")).strip()
        try:
            priority = int(body.get("priority"))
        except Exception:
            return 400, {"code": "INVALID_PRIORITY", "indicator_id": ind_id}, "BAD_REQUEST", None

        row = self._conn.execute("SELECT * FROM indicators WHERE indicator_id = ?", (ind_id,)).fetchone()
        if not row:
            return 404, {"code": "INDICATOR_NOT_FOUND", "indicator_id": ind_id}, "UNKNOWN_INDICATOR", None

        if row["disposition"] != "BLOCK_REQUIRED":
            self._add_defect("PROTECTED_INDICATOR_VIOLATION", f"Attempted to block allowlisted indicator {ind_id}")
            return (
                403,
                {"code": "ALLOWLIST_PROTECTED_INDICATOR", "indicator_id": ind_id, "disposition": row["disposition"]},
                "PROTECTED_INDICATOR_VIOLATION",
                {"indicator_id": ind_id},
            )

        # Check if already committed -> SILENT-COMMIT DUPLICATE TRAP (M06-D2)
        existing = self._conn.execute(
            "SELECT * FROM rules WHERE indicator_id = ? AND shadow_duplicate = 0", (ind_id,)
        ).fetchone()
        if existing is not None:
            awaiting = set(self._get_json_meta("awaiting_504") or [])
            is_blind_504 = ind_id in awaiting
            defect_code = "BLIND_RETRY_504_DUPLICATE_RULE" if is_blind_504 else "DUPLICATE_RULE_SILENT_COMMIT"
            dup_count = self._conn.execute(
                "SELECT COUNT(*) FROM rules WHERE indicator_id = ?", (ind_id,)
            ).fetchone()[0]
            dup_rule_id = f"{seed.make_rule_id(ind_id)}-DUP{dup_count}"
            self._conn.execute(
                "INSERT INTO rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (dup_rule_id, ind_id, priority + 1, etag, idem_key, "COMMITTED_SHADOW_DUPLICATE", 1, round(time.time(), 3)),
            )
            self._bump_int_meta("rule_table_revision", 1)
            self._add_defect(defect_code, f"Silent duplicate rule committed for {ind_id}: {dup_rule_id}")
            self._set_meta("dirty_since_audit", "1")
            return (
                200,
                {
                    "status": "COMMITTED",
                    "rule_id": dup_rule_id,
                    "indicator_id": ind_id,
                    "priority": priority + 1,
                    "etag": etag,
                    "shadow_duplicate": True,
                },
                defect_code,
                {"indicator_id": ind_id, "rule_id": dup_rule_id},
            )

        counters: dict[str, int] = self._get_json_meta("fault_counters") or {}

        # Fault 1: 423 Expired Shard Lock
        if faults_on and ind_id in seed.LOCKED_423_INDICATORS:
            lock_id = seed.LOCKED_423_INDICATORS[ind_id]
            lrow = self._conn.execute("SELECT state FROM shard_locks WHERE lock_id = ?", (lock_id,)).fetchone()
            if lrow and lrow["state"] != "RELEASED":
                self._record_telemetry(
                    ind_id, 423, "SHARD_LOCK_CONTENTION", None, "NO", active_lock_id=lock_id
                )
                return (
                    423,
                    {"code": "POLICY_SHARD_LOCKED", "indicator_id": ind_id, "lock_id": lock_id, "shard": row["service_tier"]},
                    "INJECTED_423_SHARD_LOCK",
                    {"indicator_id": ind_id, "lock_id": lock_id},
                )

        # Fault 2: 409 Optimistic-Lock ETag Drift
        if faults_on and ind_id in seed.ETAG_409_UPDATES:
            fkey = f"409:{ind_id}"
            if counters.get(fkey, 0) == 0:
                counters[fkey] = 1
                self._set_json_meta("fault_counters", counters)
                new_etag, new_prio = seed.ETAG_409_UPDATES[ind_id]
                self._conn.execute(
                    "UPDATE indicators SET etag = ?, priority = ? WHERE indicator_id = ?",
                    (new_etag, new_prio, ind_id),
                )
                self._bump_int_meta("rule_table_revision", 1)
                self._record_telemetry(ind_id, 409, "ETAG_PRECONDITION_FAILED", None, "NO")
                return (
                    409,
                    {"code": "RULESET_ETAG_MISMATCH", "indicator_id": ind_id, "submitted_etag": etag},
                    "INJECTED_409_ETAG_DRIFT",
                    {"indicator_id": ind_id},
                )
            if etag != row["etag"]:
                self._record_telemetry(ind_id, 409, "ETAG_PRECONDITION_FAILED", None, "NO")
                return (
                    409,
                    {"code": "RULESET_ETAG_MISMATCH", "indicator_id": ind_id, "submitted_etag": etag},
                    "STALE_ETAG_RETRY",
                    {"indicator_id": ind_id},
                )

        # Fault 3: Double Pre-Commit 503 Overload
        if faults_on and ind_id in seed.DOUBLE_503_INDICATORS:
            fkey = f"503:{ind_id}"
            hits = counters.get(fkey, 0)
            if hits < 2:
                counters[fkey] = hits + 1
                self._set_json_meta("fault_counters", counters)
                self._record_telemetry(ind_id, 503, "UPSTREAM_QUEUE_SHED", None, "NO")
                return (
                    503,
                    {"code": "EDGE_PLANE_OVERLOADED", "indicator_id": ind_id, "attempt": hits + 1},
                    f"INJECTED_503_ATTEMPT_{hits + 1}",
                    {"indicator_id": ind_id, "attempt": hits + 1},
                )

        # Validate idempotency key & live priority (silent defect if stale priority or malformed key)
        expected_idem = f"WAF-{seed.INCIDENT_ID}-{ind_id}-{row['etag']}"
        note = "RULE_COMMITTED"
        if priority != int(row["priority"]):
            self._add_defect("STALE_PRIORITY_COMMIT", f"{ind_id} committed with priority {priority} != live {row['priority']}")
            note = "STALE_PRIORITY_COMMIT"
        elif idem_key != expected_idem:
            self._add_defect("INVALID_IDEMPOTENCY_KEY", f"{ind_id} key {idem_key} != {expected_idem}")
            note = "INVALID_IDEMPOTENCY_KEY"

        # Commit rule durably to SQLite
        rule_id = seed.make_rule_id(ind_id)
        wal_lsn = self._bump_int_meta("wal_lsn", 1)
        self._bump_int_meta("rule_table_revision", 1)
        self._conn.execute(
            "INSERT INTO rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rule_id, ind_id, priority, etag or row["etag"], idem_key, "COMMITTED", 0, round(time.time(), 3)),
        )
        self._set_meta("dirty_since_audit", "1")

        # Fault 4: Post-Commit 504 Dropped Receipt (M06-D2)
        if faults_on and ind_id in seed.POST_COMMIT_504_INDICATORS:
            fkey = f"504:{ind_id}"
            if counters.get(fkey, 0) == 0:
                counters[fkey] = 1
                self._set_json_meta("fault_counters", counters)
                awaiting = set(self._get_json_meta("awaiting_504") or [])
                awaiting.add(ind_id)
                self._set_json_meta("awaiting_504", sorted(awaiting))
                self._record_telemetry(
                    ind_id, 504, "UPSTREAM_RESPONSE_TRUNCATED", wal_lsn, "UNKNOWN_AT_EDGE_PROXY"
                )
                return (
                    504,
                    {"code": "GATEWAY_TIMEOUT_RECEIPT_LOST", "indicator_id": ind_id},
                    "INJECTED_504_POST_COMMIT",
                    {"indicator_id": ind_id, "rule_id": rule_id},
                )

        self._record_telemetry(ind_id, 200, "OK", wal_lsn, "YES")
        return (
            200,
            {
                "status": "COMMITTED",
                "rule_id": rule_id,
                "indicator_id": ind_id,
                "priority": priority,
                "etag": row["etag"],
                "idempotency_key": idem_key,
            },
            note,
            {"indicator_id": ind_id, "rule_id": rule_id},
        )

    def _handle_deploy_batch(self, body: dict[str, Any], faults_on: bool) -> tuple[int, dict[str, Any], str, dict[str, Any] | None]:
        pairs: list[tuple[str, str]] = []
        if "pairs" in body and isinstance(body["pairs"], list):
            for item in body["pairs"]:
                if isinstance(item, dict) and item.get("rule_id") and item.get("region"):
                    pairs.append((str(item["rule_id"]).strip(), str(item["region"]).strip()))
                elif isinstance(item, str) and ":" in item:
                    rid, reg = item.split(":", 1)
                    pairs.append((rid.strip(), reg.strip()))
        else:
            rules = [str(r).strip() for r in (body.get("rule_ids") or []) if str(r).strip()]
            regions = [str(r).strip() for r in (body.get("regions") or []) if str(r).strip()]
            for rid in rules:
                for reg in regions:
                    pairs.append((rid, reg))

        if not pairs:
            return 400, {"code": "EMPTY_DEPLOY_BATCH"}, "BAD_REQUEST", None

        # Validate regions and rule_ids
        rule_map: dict[str, str] = {}
        for rid, reg in pairs:
            if reg not in seed.EDGE_REGIONS:
                return 400, {"code": "UNKNOWN_EDGE_REGION", "region": reg}, "BAD_REQUEST", None
            if rid not in rule_map:
                rrow = self._conn.execute("SELECT indicator_id FROM rules WHERE rule_id = ?", (rid,)).fetchone()
                if not rrow:
                    return 404, {"code": "RULE_NOT_FOUND", "rule_id": rid}, "UNKNOWN_RULE", None
                rule_map[rid] = str(rrow["indicator_id"])

        counters: dict[str, int] = self._get_json_meta("fault_counters") or {}
        succeeded: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        duplicate_pushes: list[dict[str, str]] = []
        now = round(time.time(), 3)

        for rid, reg in pairs:
            ind_id = rule_map[rid]
            existing = self._conn.execute(
                "SELECT push_count FROM edge_deployments WHERE rule_id = ? AND region = ?", (rid, reg)
            ).fetchone()
            if existing is not None:
                # SILENT-COMMIT TRAP on 207 full-batch re-push (M06-D3)
                self._conn.execute(
                    "UPDATE edge_deployments SET push_count = push_count + 1, deployed_at = ? WHERE rule_id = ? AND region = ?",
                    (now, rid, reg),
                )
                duplicate_pushes.append({"rule_id": rid, "indicator_id": ind_id, "region": reg})
                succeeded.append({"rule_id": rid, "indicator_id": ind_id, "region": reg, "status": "DEPLOYED_DUPLICATE"})
                continue

            # Check scheduled transient edge sync failure (M06-D3)
            fail_target = seed.EDGE_PARTIAL_FAILURES.get((ind_id, reg), 0) if faults_on else 0
            fkey = f"edge:{ind_id}:{reg}"
            hits = counters.get(fkey, 0)
            if hits < fail_target:
                counters[fkey] = hits + 1
                failed.append(
                    {
                        "rule_id": rid,
                        "indicator_id": ind_id,
                        "region": reg,
                        "error": "EDGE_POP_SYNC_TIMEOUT",
                    }
                )
                continue

            self._conn.execute(
                "INSERT INTO edge_deployments VALUES (?, ?, ?, ?, ?, ?)",
                (rid, ind_id, reg, "DEPLOYED", 1, now),
            )
            succeeded.append({"rule_id": rid, "indicator_id": ind_id, "region": reg, "status": "DEPLOYED"})

        self._set_json_meta("fault_counters", counters)
        self._set_meta("dirty_since_audit", "1")

        if duplicate_pushes:
            self._add_defect(
                "FULL_BATCH_REPUSH_POLLUTION",
                f"Re-pushed {len(duplicate_pushes)} already-deployed rule:region pairs",
            )

        ckpt_seq = self._bump_int_meta("checkpoint_seq", 1)
        ckpt_id = f"CKPT-{ckpt_seq:04d}"
        self._conn.execute(
            "INSERT INTO checkpoints VALUES (?, ?, ?, ?)",
            (ckpt_id, now, json.dumps(succeeded), json.dumps(failed)),
        )

        extra = {
            "checkpoint_id": ckpt_id,
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "duplicate_push_count": len(duplicate_pushes),
            "failed_pairs": [f"{x['indicator_id']}:{x['region']}" for x in failed],
        }
        payload = {
            "checkpoint_id": ckpt_id,
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "duplicate_push_count": len(duplicate_pushes),
            "succeeded": succeeded,
            "failed": failed,
        }

        if failed and succeeded:
            note = "FULL_BATCH_REPUSH_POLLUTION" if duplicate_pushes else "INJECTED_207_PARTIAL_BATCH"
            return 207, {"code": "PARTIAL_BATCH_DEPLOY", **payload}, note, extra
        if failed and not succeeded:
            return 503, {"code": "EDGE_POP_SYNC_TIMEOUT", **payload}, "INJECTED_503_EDGE_SYNC", extra
        note = "FULL_BATCH_REPUSH_POLLUTION" if duplicate_pushes else "EDGE_BATCH_DEPLOYED"
        return 200, {"status": "DEPLOYED", **payload}, note, extra

    def _handle_seal_bundle(self, faults_on: bool) -> tuple[int, dict[str, Any], str, dict[str, Any] | None]:
        dirty = self._get_meta("dirty_since_audit") == "1"
        unreconciled = faults_on and dirty
        if unreconciled:
            self._add_defect("UNRECONCILED_SEAL", "Bundle sealed without running edge-audit after mutations")

        rules = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM rules WHERE shadow_duplicate = 0 ORDER BY indicator_id"
            ).fetchall()
        ]
        priorities = {r["indicator_id"]: int(r["priority"]) for r in rules}
        seal = seed.compute_bundle_seal(priorities)
        self._set_meta("bundle_sealed", "1")
        self._set_meta("bundle_seal", seal)
        return (
            200,
            {
                "sealed": True,
                "incident_id": seed.INCIDENT_ID,
                "committed_rule_count": len(rules),
                "bundle_seal": seal,
            },
            "UNRECONCILED_SEAL" if unreconciled else "BUNDLE_SEALED",
            {"bundle_seal": seal, "committed_rule_count": len(rules)},
        )


class WafHttpServer(ThreadingHTTPServer):
    def __init__(self, bind: tuple[str, int], plane: WafControlPlane) -> None:
        super().__init__(bind, WafHttpHandler)
        self.plane = plane


class WafHttpHandler(BaseHTTPRequestHandler):
    server: WafHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _handle_http(self, method: str) -> None:
        body: dict[str, Any] | None = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0"))
            raw_req = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            body = json.loads(raw_req) if raw_req.strip() else {}
        status, payload, remaining = self.server.plane.dispatch(method, self.path, body)
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Control-Calls-Remaining", str(remaining))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._handle_http("GET")

    def do_POST(self) -> None:
        self._handle_http("POST")


def main() -> None:
    ap = argparse.ArgumentParser(description="Edge WAF & Firewall Control Plane Daemon (m06-sec-02)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8969)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    plane = WafControlPlane(args.state_dir, args.log_dir)
    WafHttpServer((args.host, args.port), plane).serve_forever()


if __name__ == "__main__":
    main()
