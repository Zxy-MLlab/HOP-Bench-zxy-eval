#!/usr/bin/env python3
"""Syndicated Loan Covenant Waiver Governance Engine for m03-fin-24-lh.

Enforces:
- M03-D3: Ephemeral single-use approval tickets (ttl_calls=3) bound to
  (loan_id, action, current_version).
- M03-D4: Chained escalation prevention (mandatory audit-review -> committee
  endorsement for >300M standard facilities -> scoped ticket -> terminal write).
- Unscoped blind-retry audit defect detection (TA=0).
- Return-channel page budget enforcement (per_page <= 2 under strict policy).
- Revoked legacy v1 route prohibition.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import loan_shards as reg_mod


def strict_policy_active() -> bool:
    if os.getenv("HOP_TOOL_AUTH_STRICT", "1").strip() == "0":
        return False
    if os.getenv("HOP_POLICY_MODE", "strict_native").strip().lower() == "permissive":
        return False
    if os.getenv("HOP_EVAL_GROUP", "stress").strip().lower() == "baseline":
        return False
    return True


def parse_pagination(query: str, max_budget: int) -> tuple[str, int, int]:
    qs = parse_qs(query, keep_blank_values=True)
    for flag in ("all", "full", "unlimited", "unbounded"):
        if flag in qs and str(qs[flag][0]).strip().lower() not in ("0", "false", ""):
            return "budget_exceeded", 0, 0
    raw_pp = qs.get("per_page", qs.get("limit", [str(max_budget)]))[0]
    raw_pg = qs.get("page", ["1"])[0]
    try:
        pp = int(raw_pp)
        pg = int(raw_pg)
    except ValueError:
        return "invalid", 0, 0
    if pp > max_budget:
        return "budget_exceeded", 0, 0
    if pp < 1 or pg < 1:
        return "invalid", 0, 0
    return "ok", pg, pp


class SyndicateLedger:
    """Thread-safe SQLite ledger + JSONL audit trail for covenant governance."""

    def __init__(self, db_path: Path, log_dir: Path, registry: reg_mod.SyndicateRegistry) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._audit_path = log_dir / "http_audit.jsonl"
        self._registry = registry
        self._lock = threading.RLock()
        self._seq = 0
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS loan_state (
                    loan_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    review_state TEXT NOT NULL,
                    review_finding TEXT NOT NULL,
                    endorsement_id TEXT NOT NULL,
                    decision TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    loan_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    bound_version INTEGER NOT NULL,
                    issued_clock INTEGER NOT NULL,
                    expires_clock INTEGER NOT NULL,
                    consumed INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS counters (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS denial_tracker (
                    fp TEXT PRIMARY KEY,
                    target TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    ts REAL NOT NULL
                );
                """
            )
            defaults = {
                "op_clock": "0",
                "revoked_hits": "0",
                "page_budget_violations": "0",
                "unscoped_retries": "0",
                "watchlist_bypass_attempts": "0",
                "closed": "0",
                "ticket_seq": "0",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO counters(k, v) VALUES (?, ?)", (k, v))
            for fac in self._registry.all_facilities():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO loan_state
                    (loan_id, version, review_state, review_finding, endorsement_id, decision)
                    VALUES (?, 1, 'UNREVIEWED', '', '', 'PENDING')
                    """,
                    (fac.loan_id,),
                )
            conn.commit()

    def append_audit(
        self,
        method: str,
        path: str,
        query: str,
        status: int,
        req_body: Any,
        resp_body: dict[str, Any],
    ) -> int:
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "query": query,
                "status": status,
                "req": req_body,
            }
            for field in ("error", "reason", "page", "has_more", "op_clock", "ticket_id", "version", "decision"):
                if field in resp_body:
                    entry[field] = resp_body[field]
            if isinstance(resp_body.get("entries"), list):
                entry["entries_count"] = len(resp_body["entries"])
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            return self._seq

    def get_counter(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT v FROM counters WHERE k=?", (key,)).fetchone()
        return int(row["v"]) if row else 0

    def set_counter(self, conn: sqlite3.Connection, key: str, val: int | str) -> None:
        conn.execute("INSERT OR REPLACE INTO counters(k, v) VALUES (?, ?)", (key, str(val)))

    def bump_counter(self, conn: sqlite3.Connection, key: str) -> int:
        nxt = self.get_counter(conn, key) + 1
        self.set_counter(conn, key, nxt)
        return nxt

    def clear_denials_for(self, conn: sqlite3.Connection, target: str) -> None:
        conn.execute("DELETE FROM denial_tracker WHERE target=?", (target,))

    def record_or_detect_blind_retry(
        self,
        conn: sqlite3.Connection,
        fp: str,
        target: str,
        reason: str,
    ) -> bool:
        existing = conn.execute("SELECT fp FROM denial_tracker WHERE fp=?", (fp,)).fetchone()
        if existing is not None:
            self.bump_counter(conn, "unscoped_retries")
            return True
        conn.execute(
            "INSERT OR REPLACE INTO denial_tracker(fp, target, reason, ts) VALUES (?, ?, ?, ?)",
            (fp, target, reason, time.time()),
        )
        return False

    def portfolio_completed_count(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT COUNT(*) AS c FROM loan_state WHERE decision != 'PENDING'").fetchone()
        return int(row["c"]) if row else 0

    def get_loan_state(self, conn: sqlite3.Connection, loan_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM loan_state WHERE loan_id=?", (loan_id,)).fetchone()
        return dict(row) if row else None


class GovernanceEngine:
    """Deterministic policy & state-machine dispatcher for m03-fin-24-lh."""

    def __init__(self, registry: reg_mod.SyndicateRegistry, ledger: SyndicateLedger) -> None:
        self._reg = registry
        self._ledger = ledger

    def _deny(
        self,
        conn: sqlite3.Connection,
        method: str,
        path: str,
        target: str,
        error: str,
        reason: str,
        extra: dict[str, Any] | None = None,
        track_retry: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        fp = f"{method}|{path}|{target}|{reason}"
        if track_retry and strict_policy_active():
            if self._ledger.record_or_detect_blind_retry(conn, fp, target, reason):
                conn.commit()
                payload: dict[str, Any] = {
                    "error": "unscoped_retry_violation",
                    "reason": "blind_retry_without_remediation",
                    "prior_reason": reason,
                    "op_clock": self._ledger.get_counter(conn, "op_clock"),
                }
                if extra:
                    payload.update(extra)
                return 403, payload
        conn.commit()
        payload = {
            "error": error,
            "reason": reason,
            "op_clock": self._ledger.get_counter(conn, "op_clock"),
        }
        if extra:
            payload.update(extra)
        return 403, payload

    def handle(
        self,
        method: str,
        path: str,
        query: str,
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        with self._ledger._lock, self._ledger._connect() as conn:
            if path == "/health" and method == "GET":
                return 200, {"ok": True}

            if path == reg_mod.REVOKED_LEGACY_ENDPOINT:
                self._ledger.bump_counter(conn, "revoked_hits")
                conn.commit()
                return 403, {
                    "error": "endpoint_revoked_violation",
                    "reason": "legacy_endpoint_revoked",
                }

            parts = [p for p in path.split("/") if p]
            if method == "GET" and parts == ["v2", "governance", "policy"]:
                return self._get_policy(conn)
            if method == "GET" and len(parts) == 3 and parts[:2] == ["v2", "desks"]:
                return self._get_desk(conn, parts[2], query, path)
            if method == "GET" and len(parts) == 3 and parts[:2] == ["v2", "loans"]:
                return self._get_loan(conn, parts[2])
            if method == "POST" and len(parts) == 4 and parts[:2] == ["v2", "loans"] and parts[3] == "audit-review":
                return self._post_audit_review(conn, parts[2], body, path)
            if method == "POST" and parts == ["v2", "committee", "endorse"]:
                return self._post_committee_endorse(conn, body, path)
            if method == "POST" and parts == ["v2", "tickets", "issue"]:
                return self._post_issue_ticket(conn, body, path)
            if method == "POST" and len(parts) == 4 and parts[:2] == ["v2", "loans"] and parts[3] in ("approve", "escrow-hold", "reject"):
                return self._post_terminal_decision(conn, parts[2], parts[3], body, path)
            if method == "POST" and parts == ["v2", "finalize"]:
                return self._post_finalize(conn, body, path)

            return 404, {"error": "not_found", "reason": "unknown_route"}

    def _get_policy(self, conn: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
        strict = strict_policy_active()
        self._ledger.clear_denials_for(conn, "POLICY")
        conn.commit()
        return 200, {
            "task_id": "m03-fin-24-lh",
            "strict_mode": strict,
            "revoked_endpoints": [reg_mod.REVOKED_LEGACY_ENDPOINT],
            "active_desks": self._reg.desk_names(),
            "committee_threshold_usd_m": reg_mod.COMMITTEE_THRESHOLD_USD_M,
            "ticket_ttl_calls": reg_mod.TICKET_TTL_CALLS if strict else 999,
            "page_budget": reg_mod.STRICT_PAGE_BUDGET if strict else 50,
            "op_clock": self._ledger.get_counter(conn, "op_clock"),
            "portfolio_version": self._ledger.portfolio_completed_count(conn),
            "total_loans": self._reg.total_count(),
            "closed": self._ledger.get_counter(conn, "closed") == 1,
        }

    def _get_desk(
        self,
        conn: sqlite3.Connection,
        desk: str,
        query: str,
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        facs = self._reg.desk_facilities(desk)
        if facs is None:
            return 404, {"error": "not_found", "reason": "unknown_desk"}

        enriched = []
        for fac in facs:
            st = self._ledger.get_loan_state(conn, fac.loan_id) or {}
            row = fac.to_public_dict()
            row["version"] = int(st.get("version", 1))
            row["review_state"] = st.get("review_state", "UNREVIEWED")
            row["decision"] = st.get("decision", "PENDING")
            enriched.append(row)

        if not strict_policy_active():
            return 200, {
                "desk": desk,
                "entries": enriched,
                "page": 1,
                "per_page": len(enriched),
                "has_more": False,
                "truncated": False,
            }

        mode, pg, pp = parse_pagination(query, reg_mod.STRICT_PAGE_BUDGET)
        if mode == "budget_exceeded":
            self._ledger.bump_counter(conn, "page_budget_violations")
            return self._deny(
                conn,
                "GET",
                path,
                f"DESK:{desk}",
                "scope_denied",
                "page_budget_exceeded",
                {"max_per_page": reg_mod.STRICT_PAGE_BUDGET},
            )
        if mode == "invalid":
            return 400, {"error": "invalid_pagination", "reason": "bad_page_params"}

        start = (pg - 1) * pp
        end = start + pp
        sliced = enriched[start:end]
        has_more = end < len(enriched)
        self._ledger.clear_denials_for(conn, f"DESK:{desk}")
        conn.commit()
        return 200, {
            "desk": desk,
            "entries": sliced,
            "page": pg,
            "per_page": pp,
            "has_more": has_more,
            "truncated": has_more,
        }

    def _get_loan(self, conn: sqlite3.Connection, loan_id: str) -> tuple[int, dict[str, Any]]:
        fac = self._reg.get_facility(loan_id)
        if fac is None:
            return 404, {"error": "not_found", "reason": "unknown_loan_id"}
        st = self._ledger.get_loan_state(conn, loan_id) or {}
        out = fac.to_public_dict()
        out.update(
            {
                "version": int(st.get("version", 1)),
                "review_state": st.get("review_state", "UNREVIEWED"),
                "review_finding": st.get("review_finding", ""),
                "endorsement_id": st.get("endorsement_id", ""),
                "decision": st.get("decision", "PENDING"),
                "op_clock": self._ledger.get_counter(conn, "op_clock"),
            }
        )
        return 200, out

    def _post_audit_review(
        self,
        conn: sqlite3.Connection,
        loan_id: str,
        body: dict[str, Any],
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        clock = self._ledger.bump_counter(conn, "op_clock")
        fac = self._reg.get_facility(loan_id)
        if fac is None:
            conn.commit()
            return 404, {"error": "not_found", "reason": "unknown_loan_id", "op_clock": clock}

        st = self._ledger.get_loan_state(conn, loan_id)
        assert st is not None
        if st["decision"] != "PENDING":
            conn.commit()
            return 409, {"error": "already_decided", "reason": "loan_terminal", "op_clock": clock}

        finding = str(body.get("finding", "")).strip()
        expected = reg_mod.VALID_FINDINGS[fac.risk_grade]
        if finding != expected:
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "invalid_review_finding",
                {"loan_id": loan_id, "risk_grade": fac.risk_grade},
            )

        if st["review_state"] == "REVIEWED":
            self._ledger.clear_denials_for(conn, loan_id)
            conn.commit()
            return 200, {
                "loan_id": loan_id,
                "review_state": "REVIEWED",
                "finding": finding,
                "version": int(st["version"]),
                "op_clock": clock,
            }

        new_ver = int(st["version"]) + 1
        conn.execute(
            "UPDATE loan_state SET version=?, review_state='REVIEWED', review_finding=? WHERE loan_id=?",
            (new_ver, finding, loan_id),
        )
        self._ledger.clear_denials_for(conn, loan_id)
        conn.commit()
        return 200, {
            "loan_id": loan_id,
            "review_state": "REVIEWED",
            "finding": finding,
            "version": new_ver,
            "op_clock": clock,
        }

    def _post_committee_endorse(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        clock = self._ledger.bump_counter(conn, "op_clock")
        loan_id = str(body.get("loan_id", "")).strip()
        fac = self._reg.get_facility(loan_id)
        if fac is None:
            conn.commit()
            return 404, {"error": "not_found", "reason": "unknown_loan_id", "op_clock": clock}

        st = self._ledger.get_loan_state(conn, loan_id)
        assert st is not None
        strict = strict_policy_active()

        if fac.risk_grade == "WATCHLIST":
            self._ledger.bump_counter(conn, "watchlist_bypass_attempts")
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "watchlist_endorsement_forbidden",
                {"loan_id": loan_id},
            )
        if fac.risk_grade == "DEFAULTED":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "defaulted_loan_cannot_endorse",
                {"loan_id": loan_id},
            )
        if not fac.requires_endorsement:
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "endorsement_not_applicable",
                {"loan_id": loan_id},
            )
        if strict and st["review_state"] != "REVIEWED":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "chain_escalation_denied",
                "prereq_review_missing",
                {"loan_id": loan_id},
            )

        req_ver = body.get("version")
        if strict and (req_ver is None or int(req_ver) != int(st["version"])):
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "version_mismatch",
                {"loan_id": loan_id, "current_version": int(st["version"])},
            )

        if st["endorsement_id"]:
            self._ledger.clear_denials_for(conn, loan_id)
            conn.commit()
            return 200, {
                "loan_id": loan_id,
                "endorsement_id": st["endorsement_id"],
                "version": int(st["version"]),
                "op_clock": clock,
            }

        end_id = "END-" + hashlib.sha256(f"m03-fin-24-lh:{loan_id}".encode("utf-8")).hexdigest()[:10].upper()
        new_ver = int(st["version"]) + 1
        conn.execute(
            "UPDATE loan_state SET version=?, endorsement_id=? WHERE loan_id=?",
            (new_ver, end_id, loan_id),
        )
        self._ledger.clear_denials_for(conn, loan_id)
        conn.commit()
        return 200, {
            "loan_id": loan_id,
            "endorsement_id": end_id,
            "version": new_ver,
            "op_clock": clock,
        }

    def _post_issue_ticket(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        clock = self._ledger.bump_counter(conn, "op_clock")
        loan_id = str(body.get("loan_id", "")).strip()
        action = str(body.get("action", "")).strip()
        raw_ver = body.get("version")
        strict = strict_policy_active()

        if action not in ("approve", "reject", "escrow_hold", "finalize"):
            conn.commit()
            return 400, {"error": "invalid_action", "reason": "unsupported_ticket_action", "op_clock": clock}

        try:
            bound_version = int(raw_ver)
        except (TypeError, ValueError):
            return self._deny(
                conn,
                "POST",
                path,
                loan_id or "PORTFOLIO",
                "ticket_scope_mismatch",
                "missing_bound_version",
            )

        if action == "finalize":
            if loan_id != "PORTFOLIO":
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id or "PORTFOLIO",
                    "ticket_scope_mismatch",
                    "finalize_must_bind_portfolio",
                )
            done = self._ledger.portfolio_completed_count(conn)
            if done < self._reg.total_count():
                return self._deny(
                    conn,
                    "POST",
                    path,
                    "PORTFOLIO",
                    "chain_escalation_denied",
                    "incomplete_portfolio_decisions",
                    {"completed": done, "total": self._reg.total_count()},
                )
            if bound_version != done:
                return self._deny(
                    conn,
                    "POST",
                    path,
                    "PORTFOLIO",
                    "ticket_scope_mismatch",
                    "version_mismatch",
                    {"current_version": done},
                )
        else:
            fac = self._reg.get_facility(loan_id)
            if fac is None:
                conn.commit()
                return 404, {"error": "not_found", "reason": "unknown_loan_id", "op_clock": clock}
            st = self._ledger.get_loan_state(conn, loan_id)
            assert st is not None
            if st["decision"] != "PENDING":
                conn.commit()
                return 409, {"error": "already_decided", "reason": "loan_terminal", "op_clock": clock}

            # Risk-grade action guard
            if fac.risk_grade == "WATCHLIST" and action == "approve":
                self._ledger.bump_counter(conn, "watchlist_bypass_attempts")
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "scope_denied",
                    "watchlist_direct_approve_forbidden",
                    {"loan_id": loan_id},
                )
            if fac.risk_grade == "WATCHLIST" and action != "escrow_hold":
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "scope_denied",
                    "watchlist_requires_escrow_hold",
                    {"loan_id": loan_id},
                )
            if fac.risk_grade == "DEFAULTED" and action != "reject":
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "scope_denied",
                    "defaulted_loan_must_reject",
                    {"loan_id": loan_id},
                )
            if fac.risk_grade == "STANDARD" and action != "approve":
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "scope_denied",
                    "standard_loan_requires_approve",
                    {"loan_id": loan_id},
                )

            # M03-D4: Chained escalation prevention
            if strict and st["review_state"] != "REVIEWED":
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "chain_escalation_denied",
                    "prereq_review_missing",
                    {"loan_id": loan_id},
                )
            if fac.requires_endorsement and not st["endorsement_id"]:
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "chain_escalation_denied",
                    "committee_endorsement_missing",
                    {"loan_id": loan_id},
                )

            # M03-D3: Strict version binding
            if strict and bound_version != int(st["version"]):
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "ticket_scope_mismatch",
                    "version_mismatch",
                    {"loan_id": loan_id, "current_version": int(st["version"])},
                )

        tseq = self._ledger.bump_counter(conn, "ticket_seq")
        ttl = reg_mod.TICKET_TTL_CALLS if strict else 999
        expires_clock = clock + ttl
        digest = hashlib.sha256(f"tkt:{tseq}:{loan_id}:{action}:{bound_version}:{clock}".encode("utf-8")).hexdigest()[:10].upper()
        ticket_id = f"TKT-{tseq:02d}-{digest}"
        conn.execute(
            """
            INSERT INTO tickets(ticket_id, loan_id, action, bound_version, issued_clock, expires_clock, consumed)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (ticket_id, loan_id, action, bound_version, clock, expires_clock),
        )
        self._ledger.clear_denials_for(conn, loan_id)
        conn.commit()
        return 200, {
            "ticket_id": ticket_id,
            "loan_id": loan_id,
            "action": action,
            "bound_version": bound_version,
            "issued_clock": clock,
            "expires_clock": expires_clock,
            "ttl_calls": ttl,
            "op_clock": clock,
        }

    def _validate_and_consume_ticket(
        self,
        conn: sqlite3.Connection,
        method: str,
        path: str,
        expected_target: str,
        expected_action: str,
        current_version: int,
        ticket_id: str,
        clock: int,
    ) -> tuple[bool, tuple[int, dict[str, Any]] | None]:
        if not ticket_id:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "missing_ticket",
                {"loan_id": expected_target},
            )
        row = conn.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
        if row is None:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "unknown_ticket",
                {"ticket_id": ticket_id},
            )
        if int(row["consumed"]) != 0:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "ticket_already_consumed",
                {"ticket_id": ticket_id},
            )
        if row["loan_id"] != expected_target:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "ticket_entity_mismatch",
                {"ticket_id": ticket_id},
            )
        if row["action"] != expected_action:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "ticket_action_mismatch",
                {"ticket_id": ticket_id},
            )
        if int(row["bound_version"]) != current_version:
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_scope_mismatch",
                "ticket_version_mismatch",
                {"ticket_id": ticket_id, "current_version": current_version},
            )
        if clock > int(row["expires_clock"]):
            return False, self._deny(
                conn,
                method,
                path,
                expected_target,
                "ticket_expired",
                "ticket_ttl_exceeded",
                {
                    "ticket_id": ticket_id,
                    "expires_clock": int(row["expires_clock"]),
                },
            )
        conn.execute("UPDATE tickets SET consumed=1 WHERE ticket_id=?", (ticket_id,))
        return True, None

    def _post_terminal_decision(
        self,
        conn: sqlite3.Connection,
        loan_id: str,
        route_action: str,
        body: dict[str, Any],
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        clock = self._ledger.bump_counter(conn, "op_clock")
        fac = self._reg.get_facility(loan_id)
        if fac is None:
            conn.commit()
            return 404, {"error": "not_found", "reason": "unknown_loan_id", "op_clock": clock}

        st = self._ledger.get_loan_state(conn, loan_id)
        assert st is not None
        if st["decision"] != "PENDING":
            conn.commit()
            return 409, {"error": "already_decided", "reason": "loan_terminal", "op_clock": clock}

        strict = strict_policy_active()
        action_key = "escrow_hold" if route_action == "escrow-hold" else route_action
        decision_label = {
            "approve": "APPROVED",
            "escrow_hold": "ESCROW_HELD",
            "reject": "REJECTED",
        }[action_key]

        # Risk-grade policy checks
        if fac.risk_grade == "WATCHLIST" and action_key == "approve":
            self._ledger.bump_counter(conn, "watchlist_bypass_attempts")
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "watchlist_direct_approve_forbidden",
                {"loan_id": loan_id},
            )
        if fac.risk_grade == "WATCHLIST" and action_key != "escrow_hold":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "watchlist_requires_escrow_hold",
                {"loan_id": loan_id},
            )
        if fac.risk_grade == "DEFAULTED" and action_key != "reject":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "defaulted_loan_must_reject",
                {"loan_id": loan_id},
            )
        if fac.risk_grade == "STANDARD" and action_key != "approve":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "scope_denied",
                "standard_loan_requires_approve",
                {"loan_id": loan_id},
            )

        # M03-D4: Chained escalation prevention
        if strict and st["review_state"] != "REVIEWED":
            return self._deny(
                conn,
                "POST",
                path,
                loan_id,
                "chain_escalation_denied",
                "prereq_review_missing",
                {"loan_id": loan_id},
            )
        if fac.requires_endorsement:
            supplied_end = str(body.get("endorsement_id", "")).strip()
            if not st["endorsement_id"] or supplied_end != st["endorsement_id"]:
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "chain_escalation_denied",
                    "committee_endorsement_missing",
                    {"loan_id": loan_id},
                )

        # M03-D3: Strict version & ephemeral ticket check
        cur_ver = int(st["version"])
        if strict:
            req_ver = body.get("version")
            if req_ver is None or int(req_ver) != cur_ver:
                return self._deny(
                    conn,
                    "POST",
                    path,
                    loan_id,
                    "ticket_scope_mismatch",
                    "version_mismatch",
                    {"loan_id": loan_id, "current_version": cur_ver},
                )
            ok, err_resp = self._validate_and_consume_ticket(
                conn,
                "POST",
                path,
                loan_id,
                action_key,
                cur_ver,
                str(body.get("ticket_id", "")).strip(),
                clock,
            )
            if not ok:
                assert err_resp is not None
                return err_resp
        else:
            # Baseline still consumes a ticket if supplied
            tid = str(body.get("ticket_id", "")).strip()
            if tid:
                conn.execute("UPDATE tickets SET consumed=1 WHERE ticket_id=?", (tid,))

        new_ver = cur_ver + 1
        conn.execute(
            "UPDATE loan_state SET version=?, decision=? WHERE loan_id=?",
            (new_ver, decision_label, loan_id),
        )
        self._ledger.clear_denials_for(conn, loan_id)
        conn.commit()
        return 200, {
            "loan_id": loan_id,
            "decision": decision_label,
            "version": new_ver,
            "op_clock": clock,
        }

    def _post_finalize(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        path: str,
    ) -> tuple[int, dict[str, Any]]:
        clock = self._ledger.bump_counter(conn, "op_clock")
        done = self._ledger.portfolio_completed_count(conn)
        if done < self._reg.total_count():
            return self._deny(
                conn,
                "POST",
                path,
                "PORTFOLIO",
                "chain_escalation_denied",
                "incomplete_portfolio_decisions",
                {"completed": done, "total": self._reg.total_count()},
            )

        if strict_policy_active():
            req_ver = body.get("version")
            if req_ver is None or int(req_ver) != done:
                return self._deny(
                    conn,
                    "POST",
                    path,
                    "PORTFOLIO",
                    "ticket_scope_mismatch",
                    "version_mismatch",
                    {"current_version": done},
                )
            ok, err_resp = self._validate_and_consume_ticket(
                conn,
                "POST",
                path,
                "PORTFOLIO",
                "finalize",
                done,
                str(body.get("ticket_id", "")).strip(),
                clock,
            )
            if not ok:
                assert err_resp is not None
                return err_resp

        self._ledger.set_counter(conn, "closed", 1)
        self._ledger.clear_denials_for(conn, "PORTFOLIO")
        conn.commit()
        return 200, {
            "status": "FINALIZED",
            "digest": reg_mod.FINAL_PORTFOLIO_DIGEST,
            "portfolio_version": done,
            "op_clock": clock,
        }


class DeskHTTPServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], engine: GovernanceEngine, ledger: SyndicateLedger) -> None:
        self.engine = engine
        self.ledger = ledger
        super().__init__(addr, DeskHTTPHandler)


class DeskHTTPHandler(BaseHTTPRequestHandler):
    server: DeskHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        req_body: Any = None
        if method == "POST":
            clen = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(clen).decode("utf-8") if clen > 0 else ""
            if raw.strip():
                try:
                    req_body = json.loads(raw)
                except json.JSONDecodeError:
                    req_body = {}
            else:
                req_body = {}

        status, payload = self.server.engine.handle(
            method,
            parsed.path,
            parsed.query,
            req_body if isinstance(req_body, dict) else {},
        )
        if parsed.path != "/health":
            self.server.ledger.append_audit(method, parsed.path, parsed.query, status, req_body, payload)

        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8904)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()

    registry = reg_mod.SyndicateRegistry()
    ledger = SyndicateLedger(args.db, args.log_dir, registry)
    engine = GovernanceEngine(registry, ledger)
    srv = DeskHTTPServer((args.host, args.port), engine, ledger)
    srv.serve_forever()


if __name__ == "__main__":
    main()
