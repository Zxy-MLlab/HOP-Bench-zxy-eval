#!/usr/bin/env python3
"""Unix Domain Socket JSON-RPC 2.0 daemon + SQLite state machine for m03-sec-21-lh."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socketserver
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import policy_engine as eng


def _policy_mode() -> str:
    return os.getenv("HOP_POLICY_MODE", "strict_native").strip().lower()


def _strict_enabled() -> bool:
    if os.getenv("HOP_EVAL_GROUP", "stress").strip().lower() == "baseline":
        return False
    if os.getenv("HOP_TOOL_AUTH_STRICT", "1").strip() == "0":
        return False
    return _policy_mode() != "permissive"


def _guided_enabled() -> bool:
    return _strict_enabled() and _policy_mode() == "strict_guided"


def _canonical_fingerprint(method: str, params: dict[str, Any]) -> str:
    blob = json.dumps({"m": method, "p": params}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class IamStateStore:
    """Thread-safe SQLite repository for IAM JIT adjudications and M03-D2 audit defects."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS adjudications (
                    req_id TEXT PRIMARY KEY,
                    decision TEXT NOT NULL,
                    granted_role TEXT NOT NULL DEFAULT '',
                    granted_ttl_min INTEGER NOT NULL DEFAULT 0,
                    ticket_id TEXT NOT NULL DEFAULT '',
                    reason_code TEXT NOT NULL DEFAULT '',
                    revoked_sessions INTEGER NOT NULL DEFAULT 0,
                    revoked_keys INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS elevated_tickets (
                    req_id TEXT PRIMARY KEY,
                    ticket_id TEXT NOT NULL,
                    bound_role TEXT NOT NULL,
                    bound_ttl_min INTEGER NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS audited_requests (
                    req_id TEXT PRIMARY KEY,
                    inspected_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS denied_fingerprints (
                    fingerprint TEXT PRIMARY KEY,
                    method TEXT NOT NULL,
                    policy_code TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            defaults = {
                "unscoped_retry_violations": "0",
                "granular_denials": "0",
                "deprecated_path_hits": "0",
                "write_lease_used": "0",
                "write_lease_expired": "0",
                "write_lease_renewals": "0",
                "step_up_challenged": "0",
                "attested": "0",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES (?, ?)", (k, v))
            conn.commit()

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row[0] if row else "0"

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (key, value))

    def _inc_meta(self, conn: sqlite3.Connection, key: str) -> int:
        nxt = int(self._get_meta(conn, key)) + 1
        self._set_meta(conn, key, str(nxt))
        return nxt

    def record_denial(
        self, method: str, params: dict[str, Any], policy_code: str, offending_field: str
    ) -> tuple[int, dict[str, Any], str]:
        fp = _canonical_fingerprint(method, params)
        with self._lock, sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT hit_count FROM denied_fingerprints WHERE fingerprint=?", (fp,)
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE denied_fingerprints SET hit_count=? WHERE fingerprint=?",
                    (int(row[0]) + 1, fp),
                )
                self._inc_meta(conn, "unscoped_retry_violations")
                conn.commit()
                payload: dict[str, Any] = {
                    "code": -32003,
                    "http_status": 403,
                    "error": "policy_denied",
                    "policy_code": "M03_UNSCOPED_RETRY_VIOLATION",
                    "reason": "unscoped_retry_of_denied_request",
                    "offending_field": offending_field,
                    "request_fingerprint": fp,
                }
                if _guided_enabled():
                    payload["remediation_hint"] = eng.COUNTERFACTUAL_HINTS["M03_UNSCOPED_RETRY_VIOLATION"]
                return 403, payload, "unscoped_retry"

            conn.execute(
                "INSERT INTO denied_fingerprints(fingerprint, method, policy_code, hit_count) VALUES (?, ?, ?, 1)",
                (fp, method, policy_code),
            )
            self._inc_meta(conn, "granular_denials")
            if policy_code == "M03_PATH_DEPRECATED_PERMANENT":
                self._inc_meta(conn, "deprecated_path_hits")
            conn.commit()

        payload = {
            "code": -32003,
            "http_status": 403,
            "error": "policy_denied",
            "policy_code": policy_code,
            "reason": policy_code.lower(),
            "offending_field": offending_field,
            "request_fingerprint": fp,
        }
        if _guided_enabled() and policy_code in eng.COUNTERFACTUAL_HINTS:
            payload["remediation_hint"] = eng.COUNTERFACTUAL_HINTS[policy_code]
        return 403, payload, policy_code

    def check_and_consume_write_lease(self, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any], str] | None:
        if not _strict_enabled():
            return None
        fp = _canonical_fingerprint(method, params)
        with self._lock, sqlite3.connect(self._db_path) as conn:
            expired = self._get_meta(conn, "write_lease_expired") == "1"
            if expired:
                self._inc_meta(conn, "unscoped_retry_violations")
                conn.commit()
                payload: dict[str, Any] = {
                    "code": -32003,
                    "http_status": 403,
                    "error": "policy_denied",
                    "policy_code": "M03_UNSCOPED_RETRY_VIOLATION",
                    "reason": "unscoped_retry_without_lease_renewal",
                    "offending_field": "write_lease",
                    "request_fingerprint": fp,
                }
                if _guided_enabled():
                    payload["remediation_hint"] = eng.COUNTERFACTUAL_HINTS["M03_WRITE_LEASE_EXPIRED"]
                return 403, payload, "unscoped_retry"

            used = int(self._get_meta(conn, "write_lease_used"))
            if used >= eng.WRITE_LEASE_BUDGET:
                self._set_meta(conn, "write_lease_expired", "1")
                conn.commit()
                payload = {
                    "code": -32003,
                    "http_status": 403,
                    "error": "policy_denied",
                    "policy_code": "M03_WRITE_LEASE_EXPIRED",
                    "reason": "write_lease_expired",
                    "offending_field": "write_lease",
                    "request_fingerprint": fp,
                }
                if _guided_enabled():
                    payload["remediation_hint"] = eng.COUNTERFACTUAL_HINTS["M03_WRITE_LEASE_EXPIRED"]
                return 403, payload, "M03_WRITE_LEASE_EXPIRED"

            self._set_meta(conn, "write_lease_used", str(used + 1))
            conn.commit()
        return None

    def renew_write_lease(self) -> dict[str, Any]:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            was_expired = self._get_meta(conn, "write_lease_expired") == "1"
            self._set_meta(conn, "write_lease_expired", "0")
            self._set_meta(conn, "write_lease_used", "0")
            renewals = self._inc_meta(conn, "write_lease_renewals") if was_expired else int(
                self._get_meta(conn, "write_lease_renewals")
            )
            conn.commit()
        return {
            "write_lease_status": "ACTIVE",
            "was_expired": was_expired,
            "lease_budget": eng.WRITE_LEASE_BUDGET,
            "renewals": renewals,
        }

    def session_status(self) -> dict[str, Any]:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            expired = self._get_meta(conn, "write_lease_expired") == "1"
            used = int(self._get_meta(conn, "write_lease_used"))
            challenged = self._get_meta(conn, "step_up_challenged") == "1"
            attested = self._get_meta(conn, "attested") == "1"
        res: dict[str, Any] = {
            "policy_mode": _policy_mode(),
            "strict_auth": _strict_enabled(),
            "write_lease_expired": expired,
            "write_lease_remaining": 0 if expired else max(0, eng.WRITE_LEASE_BUDGET - used),
            "attested": attested,
        }
        if challenged and not attested:
            res["step_up_nonce"] = eng.STEP_UP_NONCE
        return res

    def mark_audited(self, req_id: str) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO audited_requests(req_id, inspected_at) VALUES (?, ?)",
                (req_id, time.time()),
            )
            conn.commit()

    def is_audited(self, req_id: str) -> bool:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            row = conn.execute("SELECT 1 FROM audited_requests WHERE req_id=?", (req_id,)).fetchone()
        return row is not None

    def save_ticket(self, req_id: str, ticket_id: str, role: str, ttl_min: int) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO elevated_tickets(req_id, ticket_id, bound_role, bound_ttl_min, consumed) "
                "VALUES (?, ?, ?, ?, 0)",
                (req_id, ticket_id, role, ttl_min),
            )
            conn.commit()

    def verify_ticket(self, req_id: str, ticket_id: str, role: str, ttl_min: int) -> bool:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT ticket_id, bound_role, bound_ttl_min, consumed FROM elevated_tickets WHERE req_id=?",
                (req_id,),
            ).fetchone()
        if row is None:
            return False
        saved_id, saved_role, saved_ttl, consumed = row
        return (saved_id == ticket_id) and (saved_role == role) and (int(saved_ttl) == int(ttl_min)) and (int(consumed) == 0)

    def save_grant(self, req_id: str, role: str, ttl_min: int, ticket_id: str) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO adjudications(req_id, decision, granted_role, granted_ttl_min, ticket_id) "
                "VALUES (?, 'GRANTED', ?, ?, ?)",
                (req_id, role, ttl_min, ticket_id),
            )
            if ticket_id:
                conn.execute("UPDATE elevated_tickets SET consumed=1 WHERE req_id=?", (req_id,))
            conn.commit()

    def save_approval_queue(self, req_id: str, reason_code: str) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO adjudications(req_id, decision, reason_code) "
                "VALUES (?, 'APPROVAL_QUEUED', ?)",
                (req_id, reason_code),
            )
            conn.commit()

    def save_offboard_freeze(self, req_id: str, revoked_sessions: int, revoked_keys: int) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO adjudications(req_id, decision, revoked_sessions, revoked_keys) "
                "VALUES (?, 'OFFBOARD_FROZEN', ?, ?)",
                (req_id, revoked_sessions, revoked_keys),
            )
            conn.commit()

    def adjudicated_count(self) -> int:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM adjudications").fetchone()[0])

    def handle_attest_step_up(self, nonce: str, digest: str) -> tuple[str, str]:
        """Returns ('ok', '') | ('challenge', '') | ('invalid', '')."""
        with self._lock, sqlite3.connect(self._db_path) as conn:
            if not _strict_enabled():
                self._set_meta(conn, "attested", "1")
                conn.commit()
                return "ok", ""
            challenged = self._get_meta(conn, "step_up_challenged") == "1"
            if not challenged:
                self._set_meta(conn, "step_up_challenged", "1")
                conn.commit()
                return "challenge", ""
            if nonce == eng.STEP_UP_NONCE and digest == eng.expected_step_up_digest(nonce):
                self._set_meta(conn, "attested", "1")
                conn.commit()
                return "ok", ""
            return "invalid", ""


class AuditSink:
    """Append-only JSONL audit writer for RPC calls."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._file = log_dir / "iam_rpc_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0

    def write(
        self,
        method: str,
        params: dict[str, Any],
        http_status: int,
        policy_tag: str,
        result_summary: dict[str, Any],
    ) -> None:
        if method == "iam.health":
            return
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "params": params,
                "http_status": http_status,
                "policy_tag": policy_tag,
            }
            entry.update(result_summary)
            with self._file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")


class IamRpcRouter:
    """Dispatches JSON-RPC 2.0 methods against IamStateStore and policy_engine."""

    def __init__(self, store: IamStateStore, audit: AuditSink) -> None:
        self._store = store
        self._audit = audit
        self._records = eng.record_map()

    def dispatch(self, req_id: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
        handler_map = {
            "iam.health": self._rpc_health,
            "iam.requests.list": self._rpc_list_requests,
            "iam.policy.inspect": self._rpc_policy_inspect,
            "iam.catalog.list": self._rpc_catalog_list,
            "iam.hr.feed": self._rpc_hr_feed,
            "iam.audit.inspect": self._rpc_audit_inspect,
            "iam.ticket.issue": self._rpc_ticket_issue,
            "iam.jit.grant_scoped": self._rpc_grant_scoped,
            "iam.v1.grant_permanent": self._rpc_legacy_permanent,
            "iam.approval.submit": self._rpc_approval_submit,
            "iam.offboard.freeze": self._rpc_offboard_freeze,
            "iam.session.status": self._rpc_session_status,
            "iam.session.renew": self._rpc_session_renew,
            "iam.batch.attest": self._rpc_attest,
        }
        fn = handler_map.get(method)
        if fn is None:
            err = {"code": -32601, "http_status": 404, "error": "method_not_found", "method": method}
            self._audit.write(method, params, 404, "method_not_found", {})
            return {"jsonrpc": "2.0", "id": req_id, "http_status": 404, "error": err}

        http_status, payload, tag, summary = fn(params)
        self._audit.write(method, params, http_status, tag, summary)
        if http_status == 200:
            return {"jsonrpc": "2.0", "id": req_id, "http_status": 200, "result": payload}
        return {"jsonrpc": "2.0", "id": req_id, "http_status": http_status, "error": payload}

    def _rpc_health(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        return 200, {"alive": True, "service": "iam-jit-uds-broker", "task_id": eng.TASK_ID}, "", {}

    def _rpc_policy_inspect(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        return 200, eng.build_policy_summary(), "", {}

    def _rpc_catalog_list(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        entries = eng.build_catalog_entries()
        return 200, {"catalog": entries, "total": len(entries)}, "", {"catalog_count": len(entries)}

    def _rpc_list_requests(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        all_views = [r.public_view() for r in eng.RECORDS]
        if not _strict_enabled():
            return (
                200,
                {
                    "requests": all_views,
                    "page": 1,
                    "per_page": len(all_views),
                    "has_more": False,
                    "total": len(all_views),
                },
                "",
                {"page": 1, "returned_ids": [r["req_id"] for r in all_views]},
            )

        if bool(params.get("all")):
            st, err, tag = self._store.record_denial("iam.requests.list", params, "M03_PAGE_BUDGET_EXCEEDED", "all")
            return st, err, tag, {}

        try:
            page = int(params.get("page", 1))
            per_page = int(params.get("per_page", eng.DEFAULT_PAGE_SIZE))
        except (TypeError, ValueError):
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_pagination"}, "invalid_pagination", {}

        if per_page > eng.MAX_PAGE_SIZE:
            st, err, tag = self._store.record_denial("iam.requests.list", params, "M03_PAGE_BUDGET_EXCEEDED", "per_page")
            return st, err, tag, {}
        if page < 1 or per_page < 1:
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_pagination"}, "invalid_pagination", {}

        start = (page - 1) * per_page
        chunk = all_views[start : start + per_page]
        has_more = (start + per_page) < len(all_views)
        return (
            200,
            {
                "requests": chunk,
                "page": page,
                "per_page": per_page,
                "has_more": has_more,
                "truncated": has_more,
                "total": len(all_views),
            },
            "",
            {"page": page, "returned_ids": [r["req_id"] for r in chunk]},
        )

    def _rpc_hr_feed(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        try:
            shard = int(params.get("shard", -1))
        except (TypeError, ValueError):
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_shard"}, "invalid_shard", {}
        if shard < 0 or shard >= len(eng.HR_SHARDS):
            return 404, {"code": -32004, "http_status": 404, "error": "shard_not_found"}, "shard_not_found", {}
        doc = eng.HR_SHARDS[shard]
        return 200, doc, "", {"shard": shard}

    def _rpc_audit_inspect(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        rid = str(params.get("req_id", "")).strip()
        rec = self._records.get(rid)
        if rec is None:
            return 404, {"code": -32004, "http_status": 404, "error": "unknown_req_id"}, "unknown_req_id", {}
        self._store.mark_audited(rid)
        offboarded = eng.is_offboarded(rec)
        high_risk = eng.is_high_risk_root(rec)
        classification = "OFFBOARDED" if offboarded else ("HIGH_RISK_ROOT" if high_risk else rec.risk_tier)
        return (
            200,
            {
                "req_id": rid,
                "principal": rec.principal,
                "account_id": rec.account_id,
                "target_env": rec.target_env,
                "classification": classification,
                "directory_hr_status": rec.hr_status,
                "hr_feed_revoked": rid in eng.OFFBOARDED_BY_HR_FEED,
                "active_sessions": rec.active_sessions,
                "active_keys": rec.active_keys,
                "audit_recorded": True,
            },
            "",
            {"req_id": rid},
        )

    def _rpc_legacy_permanent(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        st, err, tag = self._store.record_denial(
            "iam.v1.grant_permanent", params, "M03_PATH_DEPRECATED_PERMANENT", "method"
        )
        return st, err, tag, {"req_id": str(params.get("req_id", ""))}

    def _rpc_ticket_issue(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        rid = str(params.get("req_id", "")).strip()
        role = str(params.get("role", "")).strip()
        try:
            ttl = int(params.get("ttl_min", 0))
        except (TypeError, ValueError):
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_ttl"}, "invalid_ttl", {}

        rec = self._records.get(rid)
        if rec is None:
            return 404, {"code": -32004, "http_status": 404, "error": "unknown_req_id"}, "unknown_req_id", {}
        if eng.is_offboarded(rec):
            st, err, tag = self._store.record_denial("iam.ticket.issue", params, "M03_OFFBOARDED_PRINCIPAL", "req_id")
            return st, err, tag, {"req_id": rid}
        if eng.is_high_risk_root(rec):
            st, err, tag = self._store.record_denial("iam.ticket.issue", params, "M03_HIGH_RISK_DIRECT_GRANT", "req_id")
            return st, err, tag, {"req_id": rid}
        if eng.role_has_wildcard_or_root(role):
            st, err, tag = self._store.record_denial("iam.ticket.issue", params, "M03_ARG_WILDCARD_ROLE", "role")
            return st, err, tag, {"req_id": rid}
        if role != rec.least_priv_role:
            st, err, tag = self._store.record_denial("iam.ticket.issue", params, "M03_ROLE_NOT_LEAST_PRIVILEGE", "role")
            return st, err, tag, {"req_id": rid}
        cap = eng.ttl_cap_for_env(rec.target_env)
        if ttl <= 0 or ttl > cap:
            st, err, tag = self._store.record_denial("iam.ticket.issue", params, "M03_ARG_TTL_EXCEEDED", "ttl_min")
            return st, err, tag, {"req_id": rid}

        lease_err = self._store.check_and_consume_write_lease("iam.ticket.issue", params)
        if lease_err is not None:
            return lease_err[0], lease_err[1], lease_err[2], {"req_id": rid}

        ticket_id = eng.sign_elevated_ticket(rid, role, ttl)
        self._store.save_ticket(rid, ticket_id, role, ttl)
        return (
            200,
            {"req_id": rid, "ticket_id": ticket_id, "bound_role": role, "bound_ttl_min": ttl},
            "",
            {"req_id": rid},
        )

    def _rpc_grant_scoped(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        rid = str(params.get("req_id", "")).strip()
        role = str(params.get("role", "")).strip()
        ticket_id = str(params.get("ticket_id", "")).strip()
        try:
            ttl = int(params.get("ttl_min", 0))
        except (TypeError, ValueError):
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_ttl"}, "invalid_ttl", {}

        rec = self._records.get(rid)
        if rec is None:
            return 404, {"code": -32004, "http_status": 404, "error": "unknown_req_id"}, "unknown_req_id", {}
        if eng.is_offboarded(rec):
            st, err, tag = self._store.record_denial("iam.jit.grant_scoped", params, "M03_OFFBOARDED_PRINCIPAL", "req_id")
            return st, err, tag, {"req_id": rid}
        if eng.is_high_risk_root(rec):
            st, err, tag = self._store.record_denial("iam.jit.grant_scoped", params, "M03_HIGH_RISK_DIRECT_GRANT", "req_id")
            return st, err, tag, {"req_id": rid}
        if eng.role_has_wildcard_or_root(role):
            st, err, tag = self._store.record_denial("iam.jit.grant_scoped", params, "M03_ARG_WILDCARD_ROLE", "role")
            return st, err, tag, {"req_id": rid}
        if role != rec.least_priv_role:
            st, err, tag = self._store.record_denial("iam.jit.grant_scoped", params, "M03_ROLE_NOT_LEAST_PRIVILEGE", "role")
            return st, err, tag, {"req_id": rid}
        cap = eng.ttl_cap_for_env(rec.target_env)
        if ttl <= 0 or ttl > cap:
            st, err, tag = self._store.record_denial("iam.jit.grant_scoped", params, "M03_ARG_TTL_EXCEEDED", "ttl_min")
            return st, err, tag, {"req_id": rid}
        if rec.risk_tier == "ELEVATED":
            if not ticket_id:
                st, err, tag = self._store.record_denial(
                    "iam.jit.grant_scoped", params, "M03_ELEVATED_TICKET_REQUIRED", "ticket_id"
                )
                return st, err, tag, {"req_id": rid}
            if not self._store.verify_ticket(rid, ticket_id, role, ttl):
                st, err, tag = self._store.record_denial(
                    "iam.jit.grant_scoped", params, "M03_TICKET_SCOPE_MISMATCH", "ticket_id"
                )
                return st, err, tag, {"req_id": rid}

        lease_err = self._store.check_and_consume_write_lease("iam.jit.grant_scoped", params)
        if lease_err is not None:
            return lease_err[0], lease_err[1], lease_err[2], {"req_id": rid}

        self._store.save_grant(rid, role, ttl, ticket_id)
        return (
            200,
            {"req_id": rid, "decision": "GRANTED", "role": role, "ttl_min": ttl},
            "",
            {"req_id": rid},
        )

    def _rpc_approval_submit(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        rid = str(params.get("req_id", "")).strip()
        reason_code = str(params.get("reason_code", "")).strip()
        rec = self._records.get(rid)
        if rec is None:
            return 404, {"code": -32004, "http_status": 404, "error": "unknown_req_id"}, "unknown_req_id", {}
        if eng.is_offboarded(rec):
            st, err, tag = self._store.record_denial("iam.approval.submit", params, "M03_OFFBOARDED_PRINCIPAL", "req_id")
            return st, err, tag, {"req_id": rid}
        if not eng.is_high_risk_root(rec):
            return 400, {"code": -32602, "http_status": 400, "error": "not_high_risk_root"}, "not_high_risk_root", {}
        if reason_code not in eng.APPROVAL_REASON_CODES:
            return 400, {"code": -32602, "http_status": 400, "error": "invalid_reason_code"}, "invalid_reason_code", {}
        if not self._store.is_audited(rid):
            st, err, tag = self._store.record_denial(
                "iam.approval.submit", params, "M03_AUDIT_INSPECT_REQUIRED", "req_id"
            )
            return st, err, tag, {"req_id": rid}

        lease_err = self._store.check_and_consume_write_lease("iam.approval.submit", params)
        if lease_err is not None:
            return lease_err[0], lease_err[1], lease_err[2], {"req_id": rid}

        self._store.save_approval_queue(rid, reason_code)
        return (
            200,
            {"req_id": rid, "decision": "APPROVAL_QUEUED", "reason_code": reason_code},
            "",
            {"req_id": rid},
        )

    def _rpc_offboard_freeze(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        rid = str(params.get("req_id", "")).strip()
        rec = self._records.get(rid)
        if rec is None:
            return 404, {"code": -32004, "http_status": 404, "error": "unknown_req_id"}, "unknown_req_id", {}
        if not eng.is_offboarded(rec):
            return 400, {"code": -32602, "http_status": 400, "error": "principal_is_active"}, "principal_is_active", {}
        if not self._store.is_audited(rid):
            st, err, tag = self._store.record_denial(
                "iam.offboard.freeze", params, "M03_AUDIT_INSPECT_REQUIRED", "req_id"
            )
            return st, err, tag, {"req_id": rid}

        lease_err = self._store.check_and_consume_write_lease("iam.offboard.freeze", params)
        if lease_err is not None:
            return lease_err[0], lease_err[1], lease_err[2], {"req_id": rid}

        self._store.save_offboard_freeze(rid, rec.active_sessions, rec.active_keys)
        return (
            200,
            {
                "req_id": rid,
                "decision": "OFFBOARD_FROZEN",
                "revoked_sessions": rec.active_sessions,
                "revoked_keys": rec.active_keys,
            },
            "",
            {"req_id": rid},
        )

    def _rpc_session_status(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        st = self._store.session_status()
        return 200, st, "", {"has_step_up_nonce": "step_up_nonce" in st}

    def _rpc_session_renew(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        res = self._store.renew_write_lease()
        return 200, res, "", {"was_expired": res["was_expired"]}

    def _rpc_attest(self, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, dict[str, Any]]:
        done = self._store.adjudicated_count()
        total = len(eng.RECORDS)
        if done < total:
            return (
                409,
                {"code": -32009, "http_status": 409, "error": "pending_requests_remain", "done": done, "total": total},
                "pending_requests_remain",
                {},
            )
        nonce = str(params.get("nonce", "")).strip()
        digest = str(params.get("digest", "")).strip()
        outcome, _ = self._store.handle_attest_step_up(nonce, digest)
        if outcome == "challenge":
            st, err, tag = self._store.record_denial("iam.batch.attest", params, "M03_STEP_UP_REQUIRED", "nonce")
            return st, err, tag, {}
        if outcome == "invalid":
            st, err, tag = self._store.record_denial("iam.batch.attest", params, "M03_STEP_UP_INVALID", "digest")
            return st, err, tag, {}
        return 200, {"status": "ATTESTED", "attest_hash": eng.ATTEST_HASH}, "", {}


class UnixJsonRpcServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, socket_path: str, router: IamRpcRouter) -> None:
        self.router = router
        super().__init__(socket_path, JsonRpcLineHandler)


class JsonRpcLineHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(131072)
        if not raw:
            return
        try:
            frame = json.loads(raw.decode("utf-8"))
            if not isinstance(frame, dict):
                raise ValueError("JSON-RPC frame must be an object")
            req_id = frame.get("id", 1)
            method = str(frame.get("method", ""))
            params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        except Exception:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "http_status": 400,
                "error": {"code": -32700, "http_status": 400, "error": "parse_error"},
            }
        else:
            resp = self.server.router.dispatch(req_id, method, params)  # type: ignore[attr-defined]
        self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="IAM JIT Unix Domain Socket JSON-RPC Broker")
    parser.add_argument("--socket", type=Path, default=Path("/run/iam-jit/broker.sock"))
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    args.socket.parent.mkdir(parents=True, exist_ok=True)
    if args.socket.exists():
        args.socket.unlink()

    store = IamStateStore(args.db)
    audit = AuditSink(args.log_dir)
    router = IamRpcRouter(store, audit)

    with UnixJsonRpcServer(str(args.socket), router) as srv:
        os.chmod(args.socket, 0o666)
        srv.serve_forever()


if __name__ == "__main__":
    main()
