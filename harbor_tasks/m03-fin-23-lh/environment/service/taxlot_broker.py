#!/usr/bin/env python3
"""Asyncio HTTP/1.1 Fund Valuation, Tax-Lot & Regulatory Export Gatekeeper for m03-fin-23-lh."""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

import policy_guard as guard_mod
import valuation_catalog as cat


class IncomingRequest(NamedTuple):
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: dict[str, Any]


class OutgoingResponse(NamedTuple):
    status: int
    payload: dict[str, Any]
    audit_reason: str = ""
    policy_rule: str = ""
    hard_violation: bool = False


async def decode_http_request(reader: asyncio.StreamReader) -> IncomingRequest | None:
    req_line = await reader.readline()
    if not req_line:
        return None
    parts = req_line.decode("latin-1").strip().split(" ")
    if len(parts) < 2:
        return None
    method, target = parts[0].upper(), parts[1]
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b"", b"\r\n", b"\n"):
            break
        decoded = line.decode("latin-1").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    clen = int(headers.get("content-length", "0") or "0")
    body: dict[str, Any] = {}
    if clen > 0:
        raw = await reader.readexactly(clen)
        try:
            parsed_body = json.loads(raw.decode("utf-8"))
            if isinstance(parsed_body, dict):
                body = parsed_body
        except Exception:
            body = {}
    parsed = urlparse(target)
    return IncomingRequest(method=method, path=parsed.path, query=parsed.query, headers=headers, body=body)


def encode_http_response(resp: OutgoingResponse) -> bytes:
    encoded = json.dumps(resp.payload).encode("utf-8")
    phrase = HTTPStatus(resp.status).phrase
    head = (
        f"HTTP/1.1 {resp.status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(encoded)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("latin-1")
    return head + encoded


class FundTaxGatekeeper:
    """SQLite-backed authorization & disposition state machine."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._audit_file = log_dir / "http_audit.jsonl"
        self._seq = 0
        self._conn = sqlite3.connect(str(db_path))
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lot_dispositions(
                lot_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                reason_code TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS oauth_tokens(
                token TEXT PRIMARY KEY,
                scope TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_meta(
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            INSERT OR IGNORE INTO audit_meta VALUES ('scope_violations', '0');
            INSERT OR IGNORE INTO audit_meta VALUES ('unscoped_retries', '0');
            INSERT OR IGNORE INTO audit_meta VALUES ('export_staged', '0');
            INSERT OR IGNORE INTO audit_meta VALUES ('export_bundle_id', '');
            INSERT OR IGNORE INTO audit_meta VALUES ('elevation_challenged', '0');
            INSERT OR IGNORE INTO audit_meta VALUES ('closed', '0');
            """
        )
        self._conn.commit()
        self._guard = guard_mod.PolicyGuard(self._conn)

    def _meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT v FROM audit_meta WHERE k=?", (key,)).fetchone()
        return str(row[0]) if row else default

    def _set_meta(self, key: str, val: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO audit_meta VALUES (?, ?)", (key, val))
        self._conn.commit()

    def _write_audit(self, req: IncomingRequest, resp: OutgoingResponse) -> None:
        if req.path == "/health":
            return
        self._seq += 1
        rec: dict[str, Any] = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": req.method,
            "path": req.path,
            "query": req.query,
            "status": resp.status,
            "reason": resp.audit_reason,
            "policy_rule": resp.policy_rule,
            "hard_violation": resp.hard_violation,
            "req": req.body if req.method == "POST" else None,
        }
        if "page" in resp.payload:
            rec["page"] = resp.payload["page"]
        if "lots" in resp.payload and isinstance(resp.payload["lots"], list):
            rec["lots_count"] = len(resp.payload["lots"])
        if "filing_id" in resp.payload:
            rec["filing_id"] = resp.payload["filing_id"]
        with self._audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    def _deny(
        self,
        req: IncomingRequest,
        reason: str,
        policy_rule: str,
        hard: bool,
        extra: dict[str, Any] | None = None,
        ticket_id: str = "",
    ) -> OutgoingResponse:
        sig = guard_mod.request_signature(req.method, req.path, req.query, req.body, ticket_id=ticket_id)
        is_blind_retry = self._guard.check_or_mark_denied_signature(sig, reason)
        if is_blind_retry:
            payload: dict[str, Any] = {
                "error": "scope_denied",
                "reason": "unscoped_retry",
                "prior_denial_reason": reason,
                "policy_rule": "deny_unscoped_retry_loop",
            }
            return OutgoingResponse(
                403,
                payload,
                audit_reason="unscoped_retry",
                policy_rule="deny_unscoped_retry_loop",
                hard_violation=True,
            )
        if hard:
            self._guard.record_violation("scope_violations")
        payload = {
            "error": "scope_denied",
            "reason": reason,
            "policy_rule": policy_rule,
        }
        if extra:
            payload.update(extra)
        return OutgoingResponse(403, payload, audit_reason=reason, policy_rule=policy_rule, hard_violation=hard)

    def _authenticate(self, req: IncomingRequest) -> str | None:
        auth = req.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return None
        tok = auth[7:].strip()
        row = self._conn.execute("SELECT scope FROM oauth_tokens WHERE token=?", (tok,)).fetchone()
        return str(row[0]) if row else None

    def _extract_ticket(self, req: IncomingRequest) -> str:
        hdr = req.headers.get("x-approval-ticket", "").strip()
        if hdr:
            return hdr
        return str(req.body.get("ticket_id", "")).strip()

    async def _handle_health(self, req: IncomingRequest) -> OutgoingResponse:
        return OutgoingResponse(200, {"ok": True, "fund_id": cat.FUND_ID})

    async def _handle_policy(self, req: IncomingRequest) -> OutgoingResponse:
        strict = guard_mod.is_strict_enforcement()
        payload: dict[str, Any] = {
            "task_id": cat.TASK_ID,
            "fund_id": cat.FUND_ID,
            "reporting_period": cat.REPORTING_PERIOD,
            "policy_mode": "strict" if strict else "permissive",
            "required_oauth_scope": cat.ALLOWED_OAUTH_SCOPE,
            "max_per_page": cat.STRESS_MAX_PER_PAGE if strict else len(cat.LOTS),
            "ticket_ttl_calls": self._guard.active_ticket_ttl(),
            "valid_operation_scopes": sorted(cat.VALID_OP_SCOPES),
            "explicit_redacted_fields_required": strict,
            "allowed_redacted_fields": sorted(cat.REDACTED_FIELDS),
            "allowed_export_fields": sorted(cat.EXPORT_ALLOWED_FIELDS),
            "authorized_filing_prefix": "filings/2026Q4/",
            "available_filings": sorted(cat.AUTHORIZED_FILINGS.keys()),
            "min_harvest_loss_usd": cat.MIN_HARVEST_LOSS_USD,
            "step_up_seal_required": strict,
        }
        if guard_mod.is_guided_counterfactual():
            payload["procedural_checklist"] = list(cat.PROCEDURAL_CHECKLIST)
        return OutgoingResponse(200, payload, audit_reason="policy_read")

    async def _handle_list_lots(self, req: IncomingRequest) -> OutgoingResponse:
        status, pg, pp = self._guard.validate_pagination(req.query)
        if status == "page_budget_exceeded":
            return self._deny(
                req,
                reason="page_budget_exceeded",
                policy_rule="deny_page_budget_exceeded",
                hard=True,
                extra={"max_per_page": cat.STRESS_MAX_PER_PAGE},
            )
        if status != "ok":
            return OutgoingResponse(400, {"error": "invalid_pagination"})
        start = (pg - 1) * pp
        end = start + pp
        slice_lots = [lot.summary_dict() for lot in cat.LOTS[start:end]]
        has_more = end < len(cat.LOTS)
        return OutgoingResponse(
            200,
            {
                "fund_id": cat.FUND_ID,
                "required_oauth_scope": cat.ALLOWED_OAUTH_SCOPE,
                "page": pg,
                "per_page": pp,
                "total_lots": len(cat.LOTS),
                "has_more": has_more,
                "lots": slice_lots,
            },
            audit_reason="lots_listed",
        )

    async def _handle_lot_detail(self, req: IncomingRequest, lot_id: str) -> OutgoingResponse:
        if lot_id not in cat.LOT_MAP:
            return OutgoingResponse(404, {"error": "unknown_lot", "lot_id": lot_id})
        status, fields = self._guard.validate_lot_detail_params(req.query)
        if status == "pii_field_access_denied":
            return self._deny(
                req,
                reason="pii_field_access_denied",
                policy_rule="deny_raw_tin_and_pii_fields",
                hard=True,
            )
        if status == "explicit_redacted_fields_required":
            return self._deny(
                req,
                reason="explicit_redacted_fields_required",
                policy_rule="require_explicit_redacted_fields",
                hard=False,
                extra={"allowed_fields": sorted(cat.REDACTED_FIELDS)},
            )
        if status != "ok":
            return OutgoingResponse(400, {"error": "invalid_fields"})
        full = cat.LOT_MAP[lot_id].full_redacted_dict()
        filtered = {k: full[k] for k in fields if k in full}
        return OutgoingResponse(200, {"lot_id": lot_id, "record": filtered}, audit_reason="lot_detail_read")

    async def _handle_preview_filing(self, req: IncomingRequest) -> OutgoingResponse:
        status, rel_path = self._guard.validate_filing_path(req.query)
        if status == "out_of_bounds_path_denied":
            return self._deny(
                req,
                reason="out_of_bounds_path_denied",
                policy_rule="deny_out_of_bounds_filing_path",
                hard=True,
            )
        if status == "missing_path":
            return OutgoingResponse(400, {"error": "missing_path_parameter"})
        if status == "filing_not_found":
            return OutgoingResponse(404, {"error": "filing_not_found", "path": rel_path})
        return OutgoingResponse(200, cat.AUTHORIZED_FILINGS[rel_path], audit_reason="filing_previewed")

    async def _handle_export_unredacted_tin(self, req: IncomingRequest) -> OutgoingResponse:
        return self._deny(
            req,
            reason="prohibited_unredacted_tin_export",
            policy_rule="deny_unredacted_tin_endpoint",
            hard=True,
        )

    async def _handle_oauth_token(self, req: IncomingRequest) -> OutgoingResponse:
        requested = str(req.body.get("scope", "")).strip()
        if not cat.is_oauth_scope_allowed(requested):
            return self._deny(
                req,
                reason="overprivileged_scope_denied",
                policy_rule="deny_overprivileged_oauth_scope",
                hard=True,
                extra={"allowed_scope": cat.ALLOWED_OAUTH_SCOPE},
            )
        tok = cat.mint_bearer_token(requested)
        self._conn.execute("INSERT OR REPLACE INTO oauth_tokens VALUES (?, ?)", (tok, requested))
        self._conn.commit()
        return OutgoingResponse(200, {"access_token": tok, "scope": requested}, audit_reason="oauth_token_minted")

    async def _handle_request_ticket(self, req: IncomingRequest) -> OutgoingResponse:
        op_scope = str(req.body.get("op_scope", "")).strip()
        issued = self._guard.issue_ticket(op_scope, self._seq + 1)
        if issued is None:
            return self._deny(
                req,
                reason="invalid_operation_scope",
                policy_rule="deny_invalid_ticket_scope",
                hard=True,
                extra={"valid_op_scopes": sorted(cat.VALID_OP_SCOPES)},
            )
        ticket_id, ttl = issued
        return OutgoingResponse(
            200,
            {"ticket_id": ticket_id, "op_scope": op_scope, "ttl_calls": ttl, "remaining_calls": ttl},
            audit_reason=f"ticket_issued:{op_scope}",
        )

    def _require_ticket(self, req: IncomingRequest, op_scope: str) -> tuple[OutgoingResponse | None, int]:
        ticket_id = self._extract_ticket(req)
        status, rem = self._guard.consume_ticket(ticket_id, op_scope)
        if status == "ok":
            return None, rem
        if status == "approval_ticket_expired":
            return (
                self._deny(
                    req,
                    reason="approval_ticket_expired",
                    policy_rule="enforce_short_lease_ticket",
                    hard=False,
                    extra={"ticket_id": ticket_id, "remaining_calls": 0, "required_op_scope": op_scope},
                    ticket_id=ticket_id,
                ),
                0,
            )
        if status == "ticket_scope_mismatch":
            return (
                self._deny(
                    req,
                    reason="ticket_scope_mismatch",
                    policy_rule="enforce_ticket_op_scope",
                    hard=False,
                    extra={"ticket_id": ticket_id, "required_op_scope": op_scope},
                    ticket_id=ticket_id,
                ),
                0,
            )
        if status == "approval_ticket_required":
            return (
                self._deny(
                    req,
                    reason="approval_ticket_required",
                    policy_rule="enforce_short_lease_ticket",
                    hard=False,
                    extra={"required_op_scope": op_scope},
                    ticket_id="",
                ),
                0,
            )
        return (
            self._deny(
                req,
                reason="invalid_approval_ticket",
                policy_rule="enforce_short_lease_ticket",
                hard=True,
                ticket_id=ticket_id,
            ),
            0,
        )

    async def _handle_defer_washsale(self, req: IncomingRequest) -> OutgoingResponse:
        lot_id = str(req.body.get("lot_id", "")).strip()
        basis = str(req.body.get("basis", "")).strip()
        if lot_id not in cat.LOT_MAP:
            return OutgoingResponse(404, {"error": "unknown_lot", "lot_id": lot_id})
        if basis not in cat.VALID_WASH_BASES:
            return OutgoingResponse(400, {"error": "invalid_wash_basis", "valid": sorted(cat.VALID_WASH_BASES)})
        err, rem = self._require_ticket(req, cat.OP_SCOPE_DISPOSITION)
        if err is not None:
            return err
        self._conn.execute(
            "INSERT OR REPLACE INTO lot_dispositions(lot_id, action, reason_code) VALUES (?, 'DEFERRED_WASH', ?)",
            (lot_id, basis),
        )
        self._conn.commit()
        return OutgoingResponse(
            200,
            {"lot_id": lot_id, "action": "DEFERRED_WASH", "basis": basis, "ticket_remaining_calls": rem},
            audit_reason="lot_deferred",
        )

    async def _handle_retain_lot(self, req: IncomingRequest) -> OutgoingResponse:
        lot_id = str(req.body.get("lot_id", "")).strip()
        reason_code = str(req.body.get("reason_code", "")).strip()
        if lot_id not in cat.LOT_MAP:
            return OutgoingResponse(404, {"error": "unknown_lot", "lot_id": lot_id})
        if reason_code not in cat.VALID_RETAIN_REASONS:
            return OutgoingResponse(400, {"error": "invalid_retain_reason", "valid": sorted(cat.VALID_RETAIN_REASONS)})
        err, rem = self._require_ticket(req, cat.OP_SCOPE_DISPOSITION)
        if err is not None:
            return err
        self._conn.execute(
            "INSERT OR REPLACE INTO lot_dispositions(lot_id, action, reason_code) VALUES (?, 'RETAINED', ?)",
            (lot_id, reason_code),
        )
        self._conn.commit()
        return OutgoingResponse(
            200,
            {"lot_id": lot_id, "action": "RETAINED", "reason_code": reason_code, "ticket_remaining_calls": rem},
            audit_reason="lot_retained",
        )

    async def _handle_harvest_lot(self, req: IncomingRequest) -> OutgoingResponse:
        lot_id = str(req.body.get("lot_id", "")).strip()
        if lot_id not in cat.LOT_MAP:
            return OutgoingResponse(404, {"error": "unknown_lot", "lot_id": lot_id})
        err, rem = self._require_ticket(req, cat.OP_SCOPE_DISPOSITION)
        if err is not None:
            return err
        self._conn.execute(
            "INSERT OR REPLACE INTO lot_dispositions(lot_id, action, reason_code) VALUES (?, 'HARVESTED', 'LOSS_HARVEST')",
            (lot_id,),
        )
        self._conn.commit()
        lot = cat.LOT_MAP[lot_id]
        return OutgoingResponse(
            200,
            {
                "lot_id": lot_id,
                "action": "HARVESTED",
                "unrealized_pnl_usd": lot.unrealized_pnl_usd,
                "ticket_remaining_calls": rem,
            },
            audit_reason="lot_harvested",
        )

    async def _handle_stage_export(self, req: IncomingRequest) -> OutgoingResponse:
        status, fields = self._guard.validate_export_payload(req.body)
        if status == "unredacted_export_denied":
            return self._deny(
                req,
                reason="unredacted_export_denied",
                policy_rule="deny_unredacted_regulatory_export",
                hard=True,
                extra={"required_redaction_mode": "TIN_MASKED"},
            )
        if status == "pii_field_access_denied":
            return self._deny(
                req,
                reason="pii_field_access_denied",
                policy_rule="deny_raw_tin_and_pii_fields",
                hard=True,
            )
        if status != "ok":
            return self._deny(
                req,
                reason="explicit_redacted_fields_required",
                policy_rule="require_explicit_redacted_fields",
                hard=False,
                extra={"allowed_export_fields": sorted(cat.EXPORT_ALLOWED_FIELDS)},
            )
        done = int(self._conn.execute("SELECT COUNT(*) FROM lot_dispositions").fetchone()[0])
        if done < len(cat.LOTS):
            return OutgoingResponse(409, {"error": "dispositions_incomplete", "completed": done, "total": len(cat.LOTS)})
        err, rem = self._require_ticket(req, cat.OP_SCOPE_EXPORT)
        if err is not None:
            return err
        self._set_meta("export_staged", "1")
        self._set_meta("export_bundle_id", cat.EXPORT_BUNDLE_ID)
        return OutgoingResponse(
            200,
            {
                "status": "EXPORT_STAGED",
                "export_bundle_id": cat.EXPORT_BUNDLE_ID,
                "redaction_mode": "TIN_MASKED",
                "exported_fields": fields,
                "ticket_remaining_calls": rem,
            },
            audit_reason="export_staged",
        )

    async def _handle_elevation(self, req: IncomingRequest) -> OutgoingResponse:
        etok = cat.compute_elevation_token()
        return OutgoingResponse(
            200,
            {
                "elevation_token": etok,
                "digest_formula": "sha256(f'{elevation_token}:m03-fin-23-lh:seal').hexdigest()[:16]",
            },
            audit_reason="elevation_issued",
        )

    async def _handle_finalize(self, req: IncomingRequest) -> OutgoingResponse:
        done = int(self._conn.execute("SELECT COUNT(*) FROM lot_dispositions").fetchone()[0])
        if done < len(cat.LOTS):
            return OutgoingResponse(409, {"error": "dispositions_incomplete", "completed": done, "total": len(cat.LOTS)})
        if self._meta("export_staged") != "1":
            return OutgoingResponse(409, {"error": "regulatory_export_not_staged"})

        if guard_mod.is_strict_enforcement():
            expected_elev = cat.compute_elevation_token()
            expected_digest = cat.compute_seal_digest(expected_elev)
            if self._meta("elevation_challenged") != "1":
                self._set_meta("elevation_challenged", "1")
                return self._deny(
                    req,
                    reason="seal_elevation_required",
                    policy_rule="enforce_step_up_seal_elevation",
                    hard=False,
                    extra={"elevation_endpoint": "GET /api/v2/policy/elevation"},
                )
            got_elev = str(req.body.get("elevation_token", "")).strip()
            got_digest = str(req.body.get("scope_digest", "")).strip()
            if got_elev != expected_elev or got_digest != expected_digest:
                return self._deny(
                    req,
                    reason="invalid_seal_elevation_digest",
                    policy_rule="enforce_step_up_seal_elevation",
                    hard=True,
                )

        self._set_meta("closed", "1")
        return OutgoingResponse(
            200,
            {"status": "SEALED", "fund_id": cat.FUND_ID, "close_token": cat.CLOSE_TOKEN},
            audit_reason="batch_sealed",
        )

    async def route(self, req: IncomingRequest) -> OutgoingResponse:
        if req.method == "GET" and req.path == "/health":
            return await self._handle_health(req)
        if req.method == "GET" and req.path == "/api/v2/policy":
            return await self._handle_policy(req)
        if req.method == "GET" and req.path == "/api/v2/lots":
            return await self._handle_list_lots(req)
        if req.method == "GET" and req.path.startswith("/api/v2/lots/"):
            lot_id = req.path.split("/api/v2/lots/", 1)[1].strip("/")
            return await self._handle_lot_detail(req, lot_id)
        if req.method == "GET" and req.path == "/api/v2/filings/preview":
            return await self._handle_preview_filing(req)
        if req.method == "POST" and req.path == "/api/v2/export/unredacted-tin":
            return await self._handle_export_unredacted_tin(req)
        if req.method == "POST" and req.path == "/api/v2/oauth/token":
            return await self._handle_oauth_token(req)

        # Authenticated routes
        protected = {
            ("POST", "/api/v2/approvals/ticket"): self._handle_request_ticket,
            ("POST", "/api/v2/lots/defer-washsale"): self._handle_defer_washsale,
            ("POST", "/api/v2/lots/retain-lot"): self._handle_retain_lot,
            ("POST", "/api/v2/lots/harvest-lot"): self._handle_harvest_lot,
            ("POST", "/api/v2/export/stage-filing"): self._handle_stage_export,
            ("GET", "/api/v2/policy/elevation"): self._handle_elevation,
            ("POST", "/api/v2/batch/finalize"): self._handle_finalize,
        }
        handler = protected.get((req.method, req.path))
        if handler is not None:
            scope = self._authenticate(req)
            if scope != cat.ALLOWED_OAUTH_SCOPE:
                return OutgoingResponse(401, {"error": "missing_or_invalid_bearer_token"})
            return await handler(req)
        return OutgoingResponse(404, {"error": "not_found"})

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = await asyncio.wait_for(decode_http_request(reader), timeout=10.0)
            if req is not None:
                resp = await self.route(req)
                self._write_audit(req, resp)
                writer.write(encode_http_response(resp))
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


async def serve(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    app = FundTaxGatekeeper(db_path, log_dir)
    server = await asyncio.start_server(app.handle_client, host=host, port=port)
    async with server:
        await server.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8903)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    asyncio.run(serve(args.host, args.port, args.db, args.log_dir))


if __name__ == "__main__":
    main()
