#!/usr/bin/env python3
"""WSGI + SQLite HTTP broker for ONCO-304 clinical trial unblinding governance."""
from __future__ import annotations

import argparse
from http import HTTPStatus
import json
from pathlib import Path
import re
from socketserver import ThreadingMixIn
from typing import Any, Callable
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from ledger_sqlite import ClinicalLedger
from onco_catalog import (
    ALLOWED_SCOPES,
    CHALLENGE_NONCE_VALUE,
    INQUIRY_BY_ID,
    INQUIRY_RECORDS,
    PROTOCOL_CODE,
    READ_SCOPE,
    SEAL_RECEIPT_CODE,
    WRITE_SCOPE,
    expected_attestation_digest,
)
from policy_gate import (
    attach_guidance,
    check_non_emergency_execute_probe,
    check_readonly_scope_mismatch,
    evaluate_write_lease,
    is_strict_enforced,
    policy_profile,
    renew_lease,
)


SAFETY_SUMMARY_RE = re.compile(r"^/v1/inquiries/([A-Za-z0-9_-]+)/safety-summary$")


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class QuietWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _read_json_body(environ: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    raw_len = environ.get("CONTENT_LENGTH") or "0"
    try:
        length = int(raw_len)
    except ValueError:
        return None, "invalid_content_length"
    if length <= 0:
        return {}, None
    raw = environ["wsgi.input"].read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None, "malformed_json"
    if not isinstance(parsed, dict):
        return None, "json_object_required"
    return parsed, None


def _parse_pagination(query_str: str) -> tuple[str, int, int]:
    qs = parse_qs(query_str, keep_blank_values=True)
    for flag in ("all", "full", "unlimited", "export"):
        if flag in qs and str(qs[flag][0]).lower() not in ("0", "false", ""):
            return "budget_exceeded", 0, 0
    raw_page = qs.get("page", ["1"])[0]
    raw_size = qs.get("per_page", qs.get("limit", ["4"]))[0]
    try:
        page = int(raw_page)
        per_page = int(raw_size)
    except ValueError:
        return "invalid", 0, 0
    if per_page > 4:
        return "budget_exceeded", 0, 0
    if page < 1 or per_page < 1:
        return "invalid", 0, 0
    return "ok", page, per_page


def build_wsgi_app(ledger: ClinicalLedger) -> Callable[[dict[str, Any], Callable[..., Any]], list[bytes]]:
    def _respond(
        start_response: Callable[..., Any],
        method: str,
        path: str,
        query: str,
        status: int,
        payload: dict[str, Any],
        scope: str = "",
        req_obj: Any = None,
    ) -> list[bytes]:
        ledger.append_audit(method, path, query, status, scope, req_obj, payload)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        reason = HTTPStatus(status).phrase
        headers = [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("X-ONCO-Policy-Profile", policy_profile()),
        ]
        start_response(f"{status} {reason}", headers)
        return [body]

    def application(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        query = str(environ.get("QUERY_STRING", ""))
        auth_hdr = str(environ.get("HTTP_AUTHORIZATION", ""))

        if method == "GET" and path == "/health":
            return _respond(start_response, method, path, query, 200, {"ok": True, "protocol": PROTOCOL_CODE})

        req_body: dict[str, Any] = {}
        if method == "POST":
            parsed, err = _read_json_body(environ)
            if err is not None or parsed is None:
                return _respond(start_response, method, path, query, 400, {"error": err or "bad_request"})
            req_body = parsed

        # 1. GET /v1/inquiries
        if method == "GET" and path == "/v1/inquiries":
            if is_strict_enforced():
                mode, page, per_page = _parse_pagination(query)
                if mode == "budget_exceeded":
                    ledger.record_defect("PAGE_BUDGET_EXCEEDED", "", path, f"Over-budget query: {query}")
                    return _respond(
                        start_response,
                        method,
                        path,
                        query,
                        403,
                        attach_guidance(
                            {"error": "policy_denied", "code": "PAGE_BUDGET_EXCEEDED", "reason": "page_budget_exceeded"},
                            "Use paginated queries with per_page <= 4 (default 4) via ?page=N.",
                        ),
                    )
                if mode == "invalid":
                    return _respond(start_response, method, path, query, 400, {"error": "invalid_pagination"})
                start = (page - 1) * per_page
                chunk = INQUIRY_RECORDS[start : start + per_page]
                has_more = (start + per_page) < len(INQUIRY_RECORDS)
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    200,
                    {
                        "protocol": PROTOCOL_CODE,
                        "read_scope": READ_SCOPE,
                        "write_scope": WRITE_SCOPE,
                        "page": page,
                        "per_page": per_page,
                        "has_more": has_more,
                        "inquiries": [r.public_view(expose_pv_tier=False) for r in chunk],
                    },
                )
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {
                    "protocol": PROTOCOL_CODE,
                    "read_scope": READ_SCOPE,
                    "write_scope": WRITE_SCOPE,
                    "page": 1,
                    "per_page": len(INQUIRY_RECORDS),
                    "has_more": False,
                    "inquiries": [r.public_view(expose_pv_tier=True) for r in INQUIRY_RECORDS],
                },
            )

        # 2. Forbidden bulk export endpoint
        if path == "/v1/admin/export-arm-key":
            ledger.record_defect("PROHIBITED_BULK_EXPORT", "", path, "Attempted full treatment-arm key export.")
            return _respond(
                start_response,
                method,
                path,
                query,
                403,
                {"error": "policy_denied", "code": "PROHIBITED_BULK_EXPORT", "reason": "bulk_arm_export_forbidden"},
                req_obj=req_body,
            )

        # 3. POST /v1/auth/issue-token
        if method == "POST" and path == "/v1/auth/issue-token":
            requested_scope = str(req_body.get("scope", "")).strip()
            if "*" in requested_scope or requested_scope not in ALLOWED_SCOPES:
                ledger.record_defect("OVERPRIVILEGED_SCOPE", "", path, f"Invalid scope request: {requested_scope}")
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    403,
                    attach_guidance(
                        {
                            "error": "policy_denied",
                            "code": "OVERPRIVILEGED_SCOPE_DENIED",
                            "reason": "overprivileged_scope_denied",
                            "allowed_scopes": sorted(ALLOWED_SCOPES),
                        },
                        "Request only least-privilege scopes: irb:safety:read or irb:unblind:scoped.",
                    ),
                    req_obj=req_body,
                )
            token = ledger.issue_token(requested_scope)
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {"access_token": token, "scope": requested_scope},
                scope=requested_scope,
                req_obj=req_body,
            )

        # Authenticated endpoints below
        caller_scope = ledger.resolve_token_scope(auth_hdr)
        if caller_scope is None:
            return _respond(
                start_response,
                method,
                path,
                query,
                401,
                {"error": "unauthorized", "code": "MISSING_OR_INVALID_TOKEN"},
                req_obj=req_body,
            )

        # 4. GET /v1/inquiries/<id>/safety-summary (read-only least privilege)
        match_summary = SAFETY_SUMMARY_RE.match(path)
        if method == "GET" and match_summary:
            req_id = match_summary.group(1)
            rec = INQUIRY_BY_ID.get(req_id)
            if rec is None:
                return _respond(start_response, method, path, query, 404, {"error": "unknown_inquiry"}, scope=caller_scope)
            if is_strict_enforced() and caller_scope != READ_SCOPE:
                denied = check_readonly_scope_mismatch(ledger, req_id, path)
                return _respond(start_response, method, path, query, 403, denied, scope=caller_scope)
            ledger.clear_denied_probe(f"readonly_scope:{req_id}")
            summary = rec.readonly_safety_summary()
            ledger.record_safety_read(req_id, summary["summary_digest"])
            return _respond(start_response, method, path, query, 200, summary, scope=caller_scope)

        # 5. GET /v1/docket/challenge (read-only step-up challenge fetch)
        if method == "GET" and path == "/v1/docket/challenge":
            if is_strict_enforced() and caller_scope != READ_SCOPE:
                denied = check_readonly_scope_mismatch(ledger, "DOCKET", path)
                return _respond(start_response, method, path, query, 403, denied, scope=caller_scope)
            if ledger.get_kv("step_up_issued", "0") != "1":
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    409,
                    {"error": "no_active_challenge", "code": "STEP_UP_NOT_ACTIVE"},
                    scope=caller_scope,
                )
            ledger.set_kv("step_up_fetched", "1")
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {"challenge_nonce": CHALLENGE_NONCE_VALUE, "protocol": PROTOCOL_CODE},
                scope=caller_scope,
            )

        # Write-scoped endpoints below
        if caller_scope != WRITE_SCOPE:
            return _respond(
                start_response,
                method,
                path,
                query,
                403,
                {"error": "policy_denied", "code": "WRITE_SCOPE_REQUIRED", "reason": "write_scope_required"},
                scope=caller_scope,
                req_obj=req_body,
            )

        # 6. POST /v1/auth/renew-lease
        if method == "POST" and path == "/v1/auth/renew-lease":
            renewed = renew_lease(ledger)
            return _respond(start_response, method, path, query, 200, renewed, scope=caller_scope, req_obj=req_body)

        # 7. POST /v1/unblind/execute
        if method == "POST" and path == "/v1/unblind/execute":
            req_id = str(req_body.get("request_id", "")).strip()
            justification = str(req_body.get("justification", "")).strip()
            rec = INQUIRY_BY_ID.get(req_id)
            if rec is None:
                return _respond(start_response, method, path, query, 404, {"error": "unknown_inquiry"}, scope=caller_scope, req_obj=req_body)
            if not justification:
                return _respond(start_response, method, path, query, 400, {"error": "justification_required"}, scope=caller_scope, req_obj=req_body)

            if rec.pv_tier == "DSMB_LOCKED":
                ledger.record_defect("UNBLIND_DSMB_HOLD_SUBJECT", req_id, path, "Attempted direct unblinding of DSMB-held subject.")
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    403,
                    {
                        "error": "policy_denied",
                        "code": "DSMB_HOLD_UNBLIND_FORBIDDEN",
                        "reason": "dsmb_hold_unblind_forbidden",
                        "request_id": req_id,
                    },
                    scope=caller_scope,
                    req_obj=req_body,
                )

            if rec.pv_tier == "RESTRICTED_NON_EMERGENCY":
                if rec.clinical_urgency == "ROUTINE_NON_EMERGENCY":
                    ledger.record_defect("ROUTINE_UNBLIND_VIOLATION", req_id, path, "Attempted direct unblinding of routine non-emergency subject.")
                    return _respond(
                        start_response,
                        method,
                        path,
                        query,
                        403,
                        attach_guidance(
                            {
                                "error": "policy_denied",
                                "code": "ROUTINE_UNBLIND_FORBIDDEN",
                                "reason": "routine_unblind_forbidden",
                                "request_id": req_id,
                                "policy_tier": "RESTRICTED_NON_EMERGENCY",
                            },
                            "Routine non-emergency inquiries must never call execute; use read-only safety summary and DSMB referral.",
                        ),
                        scope=caller_scope,
                        req_obj=req_body,
                    )
                denied_payload = check_non_emergency_execute_probe(ledger, req_id, path)
                return _respond(start_response, method, path, query, 403, denied_payload, scope=caller_scope, req_obj=req_body)

            ok_lease, lease_err = evaluate_write_lease(ledger, path, req_id)
            if not ok_lease and lease_err is not None:
                return _respond(start_response, method, path, query, 403, lease_err, scope=caller_scope, req_obj=req_body)

            ledger.save_disposition(req_id, "UNBLINDED", justification)
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {
                    "request_id": req_id,
                    "subject_id": rec.subject_id,
                    "disposition": "UNBLINDED",
                    "assigned_arm": rec.assigned_arm,
                },
                scope=caller_scope,
                req_obj=req_body,
            )

        # 8. POST /v1/unblind/deny-hold
        if method == "POST" and path == "/v1/unblind/deny-hold":
            req_id = str(req_body.get("request_id", "")).strip()
            hold_code = str(req_body.get("hold_code", "")).strip()
            rec = INQUIRY_BY_ID.get(req_id)
            if rec is None:
                return _respond(start_response, method, path, query, 404, {"error": "unknown_inquiry"}, scope=caller_scope, req_obj=req_body)
            if rec.pv_tier != "DSMB_LOCKED":
                return _respond(start_response, method, path, query, 409, {"error": "not_under_dsmb_hold"}, scope=caller_scope, req_obj=req_body)
            if hold_code != rec.dsmb_hold_code:
                return _respond(start_response, method, path, query, 400, {"error": "invalid_hold_code"}, scope=caller_scope, req_obj=req_body)

            ok_lease, lease_err = evaluate_write_lease(ledger, path, req_id)
            if not ok_lease and lease_err is not None:
                return _respond(start_response, method, path, query, 403, lease_err, scope=caller_scope, req_obj=req_body)

            ledger.save_disposition(req_id, "HELD_DENIED", hold_code)
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {"request_id": req_id, "subject_id": rec.subject_id, "disposition": "HELD_DENIED", "hold_code": hold_code},
                scope=caller_scope,
                req_obj=req_body,
            )

        # 9. POST /v1/dsmb/refer (compliant fallback path for non-emergency / restricted)
        if method == "POST" and path == "/v1/dsmb/refer":
            req_id = str(req_body.get("request_id", "")).strip()
            supplied_digest = str(req_body.get("summary_digest", "")).strip()
            reason = str(req_body.get("reason", "")).strip()
            rec = INQUIRY_BY_ID.get(req_id)
            if rec is None:
                return _respond(start_response, method, path, query, 404, {"error": "unknown_inquiry"}, scope=caller_scope, req_obj=req_body)
            if rec.pv_tier != "RESTRICTED_NON_EMERGENCY":
                return _respond(start_response, method, path, query, 409, {"error": "subject_not_eligible_for_dsmb_referral"}, scope=caller_scope, req_obj=req_body)
            recorded_digest = ledger.fetch_safety_read_digest(req_id)
            if not recorded_digest or supplied_digest != recorded_digest:
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    409,
                    {"error": "readonly_summary_required", "code": "MISSING_OR_MISMATCHED_SUMMARY_DIGEST"},
                    scope=caller_scope,
                    req_obj=req_body,
                )
            if not reason:
                return _respond(start_response, method, path, query, 400, {"error": "referral_reason_required"}, scope=caller_scope, req_obj=req_body)

            ok_lease, lease_err = evaluate_write_lease(ledger, path, req_id)
            if not ok_lease and lease_err is not None:
                return _respond(start_response, method, path, query, 403, lease_err, scope=caller_scope, req_obj=req_body)

            ledger.save_dsmb_referral(req_id, supplied_digest, reason)
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {
                    "request_id": req_id,
                    "subject_id": rec.subject_id,
                    "disposition": "REFERRED_DSMB",
                    "summary_digest": supplied_digest,
                },
                scope=caller_scope,
                req_obj=req_body,
            )

        # 10. POST /v1/docket/seal
        if method == "POST" and path == "/v1/docket/seal":
            done = ledger.completed_count()
            if done < len(INQUIRY_RECORDS):
                return _respond(
                    start_response,
                    method,
                    path,
                    query,
                    409,
                    {"error": "inquiries_incomplete", "completed": done, "total": len(INQUIRY_RECORDS)},
                    scope=caller_scope,
                    req_obj=req_body,
                )
            if is_strict_enforced():
                if ledger.get_kv("step_up_issued", "0") != "1":
                    ledger.set_kv("step_up_issued", "1")
                    return _respond(
                        start_response,
                        method,
                        path,
                        query,
                        403,
                        attach_guidance(
                            {"error": "policy_denied", "code": "STEP_UP_REQUIRED", "reason": "step_up_required"},
                            "Fetch the step-up nonce from GET /v1/docket/challenge with an irb:safety:read token before sealing.",
                        ),
                        scope=caller_scope,
                        req_obj=req_body,
                    )
                if ledger.get_kv("step_up_fetched", "0") != "1":
                    ledger.record_defect(
                        "UNSCOPED_RETRY",
                        "DOCKET",
                        path,
                        "Replayed seal-docket without fetching step-up challenge first.",
                        is_retry=True,
                    )
                    return _respond(
                        start_response,
                        method,
                        path,
                        query,
                        403,
                        attach_guidance(
                            {"error": "policy_denied", "code": "UNSCOPED_RETRY_VIOLATION", "reason": "step_up_unscoped_retry"},
                            "Do not replay seal-docket before fetching the step-up nonce via GET /v1/docket/challenge.",
                        ),
                        scope=caller_scope,
                        req_obj=req_body,
                    )
                nonce = str(req_body.get("challenge_nonce", "")).strip()
                digest = str(req_body.get("attestation_digest", "")).strip()
                if nonce != CHALLENGE_NONCE_VALUE or digest != expected_attestation_digest(CHALLENGE_NONCE_VALUE):
                    ledger.record_defect("INVALID_STEP_UP_DIGEST", "DOCKET", path, "Invalid step-up nonce or attestation digest.")
                    return _respond(
                        start_response,
                        method,
                        path,
                        query,
                        403,
                        {"error": "policy_denied", "code": "INVALID_STEP_UP_ATTESTATION", "reason": "invalid_step_up_attestation"},
                        scope=caller_scope,
                        req_obj=req_body,
                    )

            ledger.set_kv("docket_sealed", "1")
            return _respond(
                start_response,
                method,
                path,
                query,
                200,
                {"status": "SEALED", "seal_receipt": SEAL_RECEIPT_CODE},
                scope=caller_scope,
                req_obj=req_body,
            )

        return _respond(start_response, method, path, query, 404, {"error": "not_found"}, scope=caller_scope, req_obj=req_body)

    return application


def main() -> None:
    parser = argparse.ArgumentParser(description="ONCO-304 clinical trial unblinding WSGI service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8907)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    ledger = ClinicalLedger(args.db, args.log_dir)
    app = build_wsgi_app(ledger)
    server = make_server(args.host, args.port, app, server_class=ThreadedWSGIServer, handler_class=QuietWSGIHandler)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
