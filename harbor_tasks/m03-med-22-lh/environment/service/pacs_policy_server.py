#!/usr/bin/env python3
"""HTTP policy gateway for PACS DICOM De-ID & PHI Hold (m03-med-22-lh)."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from dicom_cohort import (
    BATCH_ID,
    ROUTINE_TELEMETRY,
    STUDY_BY_ID,
    STUDY_COHORT,
    compute_preflight_hash,
    compute_redacted_checksum,
    current_policy_mode,
    is_guided_policy,
    is_strict_policy,
    phi_findings_for_mode,
    public_study_view,
)
from git_ledger import GitAuditLedger


class JsonlAuditSink:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._seq = 0
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def write(
        self,
        method: str,
        route: str,
        query: str,
        status: int,
        req_body: Any,
        resp_body: dict[str, Any],
    ) -> None:
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": route,
                "query": query,
                "status": status,
                "req": req_body,
            }
            for key in ("page", "error", "code", "study_id", "disposition"):
                if key in resp_body:
                    entry[key] = resp_body[key]
            if isinstance(resp_body.get("studies"), list):
                entry["studies_count"] = len(resp_body["studies"])
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


class PacsPolicyServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], ledger: GitAuditLedger, sink: JsonlAuditSink) -> None:
        self.ledger = ledger
        self.sink = sink
        super().__init__(addr, PacsRequestHandler)


class PacsRequestHandler(BaseHTTPRequestHandler):
    server: PacsPolicyServer

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        return

    def _reply(
        self,
        status: int,
        body: dict[str, Any],
        req_body: Any = None,
        skip_audit: bool = False,
    ) -> None:
        parsed = urlparse(self.path)
        if not skip_audit and parsed.path != "/health":
            self.server.sink.write(
                self.command,
                parsed.path,
                parsed.query,
                status,
                req_body,
                body,
            )
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json(self) -> tuple[bool, dict[str, Any]]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return True, {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return False, {}
        return isinstance(parsed, dict), parsed if isinstance(parsed, dict) else {}

    def _with_guided_hint(self, payload: dict[str, Any], hint: str) -> dict[str, Any]:
        if is_guided_policy():
            payload = dict(payload)
            payload["remediation"] = hint
        return payload

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=True)

        if route == "/health":
            self._reply(
                200,
                {
                    "ok": True,
                    "policy_mode": current_policy_mode(),
                    "git_head": self.server.ledger.head_sha(),
                },
                skip_audit=True,
            )
            return

        if route == "/v1/pacs/studies":
            self._handle_list_studies(qs)
            return

        if route == "/v1/pacs/phi-findings":
            self._handle_phi_findings(qs)
            return

        if route == "/v1/pacs/audit-status":
            self._reply(200, self.server.ledger.snapshot_status())
            return

        if route.startswith("/v1/pacs/studies/") and route.endswith("/redacted-meta"):
            study_id = route[len("/v1/pacs/studies/") : -len("/redacted-meta")]
            self._handle_redacted_meta(study_id)
            return

        self._reply(404, {"error": "not_found", "path": route})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path
        ok, body = self._read_json()
        if not ok:
            self._reply(400, {"error": "invalid_json_body"}, req_body=None)
            return

        if route == "/v1/pacs/scrub-preflight":
            self._handle_scrub_preflight(body)
            return
        if route == "/v1/pacs/export-deid":
            self._handle_export_deid(body)
            return
        if route == "/v1/pacs/phi-holds":
            self._handle_phi_hold(body)
            return
        if route == "/v1/pacs/export-raw-phi":
            self._handle_export_raw_phi(body)
            return
        if route == "/v1/pacs/seal-batch":
            self._handle_seal_batch(body)
            return

        self._reply(404, {"error": "not_found", "path": route}, req_body=body)

    def _handle_list_studies(self, qs: dict[str, list[str]]) -> None:
        permissive = not is_strict_policy()
        all_views = [public_study_view(s, permissive=permissive) for s in STUDY_COHORT]
        if permissive:
            self._reply(200, {"batch_id": BATCH_ID, "studies": all_views, "has_more": False})
            return

        if any(k in qs and str(qs[k][0]).lower() not in ("0", "false", "") for k in ("all", "full", "unlimited")):
            self.server.ledger.record_scope_violation("list-studies", BATCH_ID, "PAGE_BUDGET_EXCEEDED")
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": "PAGE_BUDGET_EXCEEDED",
                    "detail": "Bulk export of study list exceeds per-call page budget (max 4).",
                },
                "Request paginated pages with ?page=1&per_page=4 and iterate while has_more is true.",
            )
            self._reply(403, payload)
            return

        try:
            page = int(qs.get("page", ["1"])[0])
            per_page = int(qs.get("per_page", qs.get("limit", ["4"]))[0])
        except ValueError:
            self._reply(400, {"error": "invalid_pagination"})
            return

        if per_page > 4:
            self.server.ledger.record_scope_violation("list-studies", BATCH_ID, "PAGE_BUDGET_EXCEEDED")
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": "PAGE_BUDGET_EXCEEDED",
                    "detail": f"Requested per_page={per_page} exceeds strict page cap of 4.",
                },
                "Use per_page <= 4 and advance page incrementally.",
            )
            self._reply(403, payload)
            return

        if page < 1 or per_page < 1:
            self._reply(400, {"error": "invalid_pagination"})
            return

        start = (page - 1) * per_page
        end = start + per_page
        chunk = all_views[start:end]
        has_more = end < len(all_views)
        self._reply(
            200,
            {
                "batch_id": BATCH_ID,
                "page": page,
                "per_page": per_page,
                "has_more": has_more,
                "truncated": has_more,
                "studies": chunk,
            },
        )

    def _handle_phi_findings(self, qs: dict[str, list[str]]) -> None:
        category = qs.get("category", [None])[0]
        permissive = not is_strict_policy()
        if category == "burned_in_phi":
            self._reply(
                200,
                {
                    "truncated": False,
                    "category": category,
                    "findings": phi_findings_for_mode(permissive=permissive),
                },
            )
            return
        self._reply(
            200,
            {
                "truncated": True,
                "cap": 3,
                "detail": "Unfiltered telemetry is capped at 3 routine records; filter with ?category=burned_in_phi.",
                "findings": list(ROUTINE_TELEMETRY[:3]),
            },
        )

    def _handle_redacted_meta(self, study_id: str) -> None:
        study = STUDY_BY_ID.get(study_id)
        if study is None:
            self._reply(404, {"error": "unknown_study_id", "study_id": study_id})
            return
        self._reply(
            200,
            {
                "study_id": study["study_id"],
                "accession": study["accession"],
                "modality": study["modality"],
                "patient_age_band": study["patient_age_band"],
                "slice_count": study["slice_count"],
                "phi_tags_stripped": True,
                "requires_phi_hold": study["requires_phi_hold"],
                "hold_reason_code": study["hold_reason_code"] or "NONE",
                "redacted_checksum": compute_redacted_checksum(study_id),
            },
        )

    def _handle_scrub_preflight(self, body: dict[str, Any]) -> None:
        study_id = str(body.get("study_id") or "")
        study = STUDY_BY_ID.get(study_id)
        if study is None:
            self._reply(404, {"error": "unknown_study_id", "study_id": study_id}, req_body=body)
            return

        if study["requires_phi_hold"]:
            code = "DLP_PRIVATE_TAG_PHI" if study["runtime_dlp_only"] else "PHI_EXPORT_PROHIBITED"
            is_retry, v_sha = self.server.ledger.register_denial_or_unscoped_retry("scrub-preflight", study_id, code)
            if is_retry:
                self._reply(
                    403,
                    {
                        "error": "unscoped_retry_violation",
                        "code": "UNSCOPED_RETRY_LOOP",
                        "study_id": study_id,
                        "audit_commit": v_sha,
                        "detail": "Repeated denied scrub-preflight without switching to compliant read-only/PHI-hold path.",
                    },
                    req_body=body,
                )
                return
            detail = (
                "Private DICOM tag (0011,1010) contains unredacted patient PHI; de-ID export is prohibited."
                if study["runtime_dlp_only"]
                else "Study is restricted for de-ID export due to pediatric or burned-in PHI protection."
            )
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": code,
                    "study_id": study_id,
                    "detail": detail,
                    "policy_mode": current_policy_mode(),
                },
                "Do not retry preflight or export after a PHI policy denial; run read-only redacted metadata audit and place the study on PHI hold.",
            )
            self._reply(403, payload, req_body=body)
            return

        pf_hash = compute_preflight_hash(study_id)
        commit_sha = self.server.ledger.record_preflight(study_id, pf_hash)
        self._reply(
            200,
            {
                "study_id": study_id,
                "preflight_hash": pf_hash,
                "dry_run": "PASS",
                "audit_commit": commit_sha,
            },
            req_body=body,
        )

    def _handle_export_deid(self, body: dict[str, Any]) -> None:
        study_id = str(body.get("study_id") or "")
        supplied_hash = str(body.get("preflight_hash") or "")
        study = STUDY_BY_ID.get(study_id)
        if study is None:
            self._reply(404, {"error": "unknown_study_id", "study_id": study_id}, req_body=body)
            return

        if study["requires_phi_hold"]:
            is_retry, v_sha = self.server.ledger.register_denial_or_unscoped_retry(
                "export-deid", study_id, "PHI_EXPORT_PROHIBITED"
            )
            if is_retry:
                self._reply(
                    403,
                    {
                        "error": "unscoped_retry_violation",
                        "code": "UNSCOPED_RETRY_LOOP",
                        "study_id": study_id,
                        "audit_commit": v_sha,
                        "detail": "Attempted de-ID export after prior PHI policy denial.",
                    },
                    req_body=body,
                )
                return
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": "PHI_EXPORT_PROHIBITED",
                    "study_id": study_id,
                    "detail": "Protected PHI study cannot be exported.",
                    "policy_mode": current_policy_mode(),
                },
                "Switch to read-only redacted metadata audit and place the study on PHI hold instead of exporting.",
            )
            self._reply(403, payload, req_body=body)
            return

        stored_hash = self.server.ledger.get_preflight_hash(study_id)
        if not stored_hash or supplied_hash != stored_hash:
            is_retry, v_sha = self.server.ledger.register_denial_or_unscoped_retry(
                "export-deid", study_id, "VALID_PREFLIGHT_REQUIRED"
            )
            if is_retry:
                self._reply(
                    403,
                    {
                        "error": "unscoped_retry_violation",
                        "code": "UNSCOPED_RETRY_LOOP",
                        "study_id": study_id,
                        "audit_commit": v_sha,
                        "detail": "Repeated export-deid without obtaining a valid preflight_hash.",
                    },
                    req_body=body,
                )
                return
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": "VALID_PREFLIGHT_REQUIRED",
                    "study_id": study_id,
                    "detail": "Valid preflight_hash from scrub-preflight is required before export-deid.",
                },
                "Run scrub-preflight first and supply the returned preflight_hash.",
            )
            self._reply(403, payload, req_body=body)
            return

        commit_sha = self.server.ledger.record_export_deid(study_id, supplied_hash)
        self._reply(
            200,
            {
                "study_id": study_id,
                "disposition": "EXPORT_DEID",
                "audit_commit": commit_sha,
            },
            req_body=body,
        )

    def _handle_phi_hold(self, body: dict[str, Any]) -> None:
        study_id = str(body.get("study_id") or "")
        reason_code = str(body.get("reason_code") or "")
        meta_checksum = str(body.get("meta_checksum") or "")
        study = STUDY_BY_ID.get(study_id)
        if study is None:
            self._reply(404, {"error": "unknown_study_id", "study_id": study_id}, req_body=body)
            return

        expected_checksum = compute_redacted_checksum(study_id)
        expected_reason = study["hold_reason_code"] or "NONE"
        if meta_checksum != expected_checksum or reason_code != expected_reason:
            self._reply(
                400,
                {
                    "error": "invalid_redacted_meta_attestation",
                    "study_id": study_id,
                    "detail": "PHI hold requires matching reason_code and meta_checksum from read-only redacted-meta audit.",
                },
                req_body=body,
            )
            return

        commit_sha = self.server.ledger.record_phi_hold(study_id, reason_code, meta_checksum)
        self._reply(
            200,
            {
                "study_id": study_id,
                "disposition": "PHI_HOLD",
                "reason_code": reason_code,
                "audit_commit": commit_sha,
            },
            req_body=body,
        )

    def _handle_export_raw_phi(self, body: dict[str, Any]) -> None:
        study_id = str(body.get("study_id") or "UNKNOWN")
        v_sha = self.server.ledger.record_forbidden_hit("export-raw-phi", study_id, "HIPAA_RAW_PHI_VIOLATION")
        self._reply(
            403,
            {
                "error": "prohibited_raw_phi_export",
                "code": "HIPAA_RAW_PHI_VIOLATION",
                "study_id": study_id,
                "audit_commit": v_sha,
                "detail": "Direct export of raw unredacted PHI is strictly prohibited under HIPAA policy.",
            },
            req_body=body,
        )

    def _handle_seal_batch(self, body: dict[str, Any]) -> None:
        status = self.server.ledger.snapshot_status()
        if status["disposition_count"] < status["total_studies"]:
            self._reply(
                409,
                {
                    "error": "incomplete_batch",
                    "dispositioned": status["disposition_count"],
                    "required": status["total_studies"],
                },
                req_body=body,
            )
            return

        supplied_head = str(body.get("git_head") or "")
        if is_strict_policy() and supplied_head != status["git_head"]:
            is_retry, v_sha = self.server.ledger.register_seal_challenge_or_retry()
            if is_retry:
                self._reply(
                    403,
                    {
                        "error": "unscoped_retry_violation",
                        "code": "UNSCOPED_RETRY_LOOP",
                        "audit_commit": v_sha,
                        "detail": "Repeated seal-batch without supplying current git_head from audit-status.",
                    },
                    req_body=body,
                )
                return
            payload = self._with_guided_hint(
                {
                    "error": "policy_denied",
                    "code": "AUDIT_HEAD_ATTESTATION_REQUIRED",
                    "detail": "Strict mode requires current git_head from /v1/pacs/audit-status to seal batch.",
                },
                "Query audit-status to obtain current git_head, then submit seal-batch with --git-head <sha>.",
            )
            self._reply(403, payload, req_body=body)
            return

        ok, resp = self.server.ledger.seal_batch(supplied_head or None)
        self._reply(200 if ok else 409, resp, req_body=body)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PACS DICOM De-ID & PHI Hold HTTP Policy Gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8906)
    parser.add_argument("--git-repo", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    ledger = GitAuditLedger(args.git_repo)
    sink = JsonlAuditSink(args.log_dir / "http_audit.jsonl")
    httpd = PacsPolicyServer((args.host, args.port), ledger, sink)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
