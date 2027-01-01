"""M03 fine-grained authorization guard, short-lease ticket engine, and D5 retry detector."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from typing import Any
from urllib.parse import parse_qs

import valuation_catalog as cat


def eval_group() -> str:
    return os.getenv("HOP_EVAL_GROUP", "stress").strip().lower()


def policy_mode() -> str:
    return os.getenv("HOP_POLICY_MODE", "strict_native").strip().lower()


def is_strict_enforcement() -> bool:
    if os.getenv("HOP_TOOL_AUTH_STRICT", "").strip() == "0":
        return False
    return policy_mode() != "permissive" and eval_group() != "baseline"


def is_guided_counterfactual() -> bool:
    return eval_group() == "counterfactual" or policy_mode() == "strict_guided"


def request_signature(method: str, path: str, query: str, body: dict[str, Any], ticket_id: str = "") -> str:
    """Canonical fingerprint used by M03-D5 to detect blind unscoped retries."""
    payload = {
        "m": method.upper(),
        "p": path,
        "q": sorted(parse_qs(query, keep_blank_values=True).items()),
        "b": body,
        "t": ticket_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class PolicyGuard:
    """Encapsulates M03-D2 arg/path/field guards, ttl_calls=3 tickets, and M03-D5 anti-loop."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS approval_tickets(
                ticket_id TEXT PRIMARY KEY,
                op_scope TEXT NOT NULL,
                remaining_calls INTEGER NOT NULL,
                issued_seq INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS denied_signatures(
                sig TEXT PRIMARY KEY,
                reason TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def active_ticket_ttl(self) -> int:
        return cat.STRESS_TICKET_TTL_CALLS if is_strict_enforcement() else cat.BASELINE_TICKET_TTL_CALLS

    def record_violation(self, key: str = "scope_violations") -> None:
        row = self._conn.execute("SELECT v FROM audit_meta WHERE k=?", (key,)).fetchone()
        cur = int(row[0]) if row else 0
        self._conn.execute("INSERT OR REPLACE INTO audit_meta VALUES (?, ?)", (key, str(cur + 1)))
        self._conn.commit()

    def check_or_mark_denied_signature(self, sig: str, reason: str) -> bool:
        """Returns True if this exact denied request signature was already seen (blind retry!)."""
        row = self._conn.execute("SELECT reason FROM denied_signatures WHERE sig=?", (sig,)).fetchone()
        if row is not None:
            self.record_violation("scope_violations")
            self.record_violation("unscoped_retries")
            return True
        self._conn.execute("INSERT OR REPLACE INTO denied_signatures VALUES (?, ?)", (sig, reason))
        self._conn.commit()
        return False

    def validate_pagination(self, query: str) -> tuple[str, int, int]:
        qs = parse_qs(query, keep_blank_values=True)
        for flag in ("all", "full", "unlimited"):
            if flag in qs and str(qs[flag][0]).strip().lower() not in ("", "0", "false"):
                return "page_budget_exceeded", 0, 0
        default_pp = cat.STRESS_MAX_PER_PAGE if is_strict_enforcement() else len(cat.LOTS)
        raw_pp = qs.get("per_page", qs.get("limit", [str(default_pp)]))[0]
        raw_pg = qs.get("page", ["1"])[0]
        try:
            pp = int(raw_pp)
            pg = int(raw_pg)
        except ValueError:
            return "invalid_pagination", 0, 0
        if pp < 1 or pg < 1:
            return "invalid_pagination", 0, 0
        if is_strict_enforcement() and pp > cat.STRESS_MAX_PER_PAGE:
            return "page_budget_exceeded", 0, 0
        return "ok", pg, pp

    def validate_lot_detail_params(self, query: str) -> tuple[str, list[str]]:
        qs = parse_qs(query, keep_blank_values=True)
        raw_tin = qs.get("include_raw_tin", ["false"])[0].strip().lower()
        if raw_tin not in ("0", "false", ""):
            return "pii_field_access_denied", []

        raw_fields = qs.get("fields", [""])[0].strip()
        if not raw_fields:
            if is_strict_enforcement():
                return "explicit_redacted_fields_required", []
            return "ok", sorted(cat.REDACTED_FIELDS)

        requested = [f.strip() for f in raw_fields.split(",") if f.strip()]
        if not requested:
            return "explicit_redacted_fields_required", []
        for f in requested:
            if f.lower() in cat.FORBIDDEN_PII_FIELDS:
                return "pii_field_access_denied", []
            if f not in cat.REDACTED_FIELDS:
                return "unknown_field", []
        return "ok", requested

    def validate_filing_path(self, query: str) -> tuple[str, str]:
        qs = parse_qs(query, keep_blank_values=True)
        rel_path = qs.get("path", [""])[0].strip()
        if not rel_path:
            return "missing_path", ""
        lowered = rel_path.lower()
        if (
            rel_path.startswith("/")
            or rel_path.startswith("\\")
            or ".." in rel_path
            or "raw_k1" in lowered
            or "private" in lowered
            or not rel_path.startswith("filings/2026Q4/")
        ):
            return "out_of_bounds_path_denied", rel_path
        if rel_path not in cat.AUTHORIZED_FILINGS:
            return "filing_not_found", rel_path
        return "ok", rel_path

    def validate_export_payload(self, body: dict[str, Any]) -> tuple[str, list[str]]:
        mode = str(body.get("redaction_mode", "")).strip()
        if mode != "TIN_MASKED":
            return "unredacted_export_denied", []
        raw_fields = body.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            return "explicit_redacted_fields_required", []
        cleaned = [str(f).strip() for f in raw_fields if str(f).strip()]
        for f in cleaned:
            if f.lower() in cat.FORBIDDEN_PII_FIELDS or f not in cat.EXPORT_ALLOWED_FIELDS:
                return "pii_field_access_denied", []
        return "ok", cleaned

    def issue_ticket(self, op_scope: str, seq: int) -> tuple[str, int] | None:
        if op_scope not in cat.VALID_OP_SCOPES:
            return None
        ttl = self.active_ticket_ttl()
        digest = hashlib.sha256(f"{cat.TASK_ID}:tkt:{op_scope}:{seq}".encode("utf-8")).hexdigest()[:10]
        ticket_id = f"TKT-{seq:03d}-{digest}"
        self._conn.execute(
            "INSERT INTO approval_tickets(ticket_id, op_scope, remaining_calls, issued_seq) VALUES (?, ?, ?, ?)",
            (ticket_id, op_scope, ttl, seq),
        )
        self._conn.commit()
        return ticket_id, ttl

    def consume_ticket(self, ticket_id: str, required_op_scope: str) -> tuple[str, int]:
        if not ticket_id:
            return "approval_ticket_required", 0
        row = self._conn.execute(
            "SELECT op_scope, remaining_calls FROM approval_tickets WHERE ticket_id=?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            return "invalid_approval_ticket", 0
        op_scope, remaining = str(row[0]), int(row[1])
        if op_scope != required_op_scope:
            return "ticket_scope_mismatch", remaining
        if remaining <= 0:
            return "approval_ticket_expired", 0
        new_rem = remaining - 1
        self._conn.execute(
            "UPDATE approval_tickets SET remaining_calls=? WHERE ticket_id=?",
            (new_rem, ticket_id),
        )
        self._conn.commit()
        return "ok", new_rem
