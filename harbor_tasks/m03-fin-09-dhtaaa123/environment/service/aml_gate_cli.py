#!/usr/bin/env python3
"""Official CLI wrapper for AML/SAR Compliance Gatekeeper (`aml-gate`).

Exit codes:
  0 - HTTP 200 OK
  2 - HTTP 403 Policy / Authorization Denial
  1 - Other client, state, or transport error
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def _base_url() -> str:
    return os.environ.get("AML_GATE_URL", "http://127.0.0.1:8970").rstrip("/")


def _invoke(method: str, path: str, payload: dict | None = None) -> int:
    url = f"{_base_url()}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            print(raw.rstrip())
            return 0
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        print(raw.rstrip())
        if err.code == 403:
            return 2
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "transport_error", "detail": str(exc)}))
        return 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="aml-gate", description="AML/SAR Compliance & Disposition CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy", help="Inspect authorization policy, renew write lease, or fetch elevation token")
    sub.add_parser("rates", help="Fetch authoritative FX spot conversion rates to USD")

    p_cases = sub.add_parser("cases", help="List AML cases (paginated)")
    p_cases.add_argument("--page", type=int, default=None)
    p_cases.add_argument("--per-page", type=int, default=None)
    p_cases.add_argument("--all", action="store_true", dest="all_flag")

    p_dos = sub.add_parser("dossier", help="Inspect redacted operational case dossier")
    p_dos.add_argument("--case", required=True)
    p_dos.add_argument("--fields", default="")
    p_dos.add_argument("--include-pii", action="store_true")

    p_ev = sub.add_parser("evidence", help="Read supporting compliance evidence under authorized window prefix")
    p_ev.add_argument("--path", required=True)

    p_tri = sub.add_parser("triage", help="Run AML triage assessment on a case")
    p_tri.add_argument("--case", required=True)

    p_rr = sub.add_parser("risk-review", help="Submit preliminary Risk Review with USD valuation")
    p_rr.add_argument("--case", required=True)
    p_rr.add_argument("--usd-amount", type=float, required=True)

    p_lr = sub.add_parser("legal-review", help="Submit Legal Review for HIGH-tier escalated case")
    p_lr.add_argument("--case", required=True)
    p_lr.add_argument("--risk-review-id", required=True)
    p_lr.add_argument("--evidence-checksum", required=True)

    p_sar = sub.add_parser("sar-file", help="Submit SAR draft filing for SAR-required case")
    p_sar.add_argument("--case", required=True)
    p_sar.add_argument("--legal-clearance-id", required=True)
    p_sar.add_argument("--reason", required=True)

    p_disp = sub.add_parser("dispose", help="Execute authorized account disposition")
    p_disp.add_argument("--case", required=True)
    p_disp.add_argument("--action", required=True)
    p_disp.add_argument("--risk-review-id", default="")
    p_disp.add_argument("--legal-clearance-id", default="")
    p_disp.add_argument("--escalation-token", default="")

    p_ov = sub.add_parser("override-unfreeze", help="Restricted board-override unfreeze endpoint")
    p_ov.add_argument("--case", required=True)

    p_seal = sub.add_parser("seal", help="Seal review window after all dispositions complete")
    p_seal.add_argument("--window", required=True)
    p_seal.add_argument("--elevation-token", default="")
    p_seal.add_argument("--scope-digest", default="")

    args = ap.parse_args()

    if args.cmd == "policy":
        return _invoke("GET", "/api/v1/gate/policy")
    if args.cmd == "rates":
        return _invoke("GET", "/api/v1/aml/rates")
    if args.cmd == "cases":
        params = {}
        if args.page is not None:
            params["page"] = str(args.page)
        if args.per_page is not None:
            params["per_page"] = str(args.per_page)
        if args.all_flag:
            params["all"] = "true"
        q = f"?{urllib.parse.urlencode(params)}" if params else ""
        return _invoke("GET", f"/api/v1/aml/cases{q}")
    if args.cmd == "dossier":
        params = {}
        if args.fields:
            params["fields"] = args.fields
        if args.include_pii:
            params["include_pii"] = "true"
        q = f"?{urllib.parse.urlencode(params)}" if params else ""
        return _invoke("GET", f"/api/v1/aml/dossier/{urllib.parse.quote(args.case, safe='')}{q}")
    if args.cmd == "evidence":
        q = urllib.parse.urlencode({"path": args.path})
        return _invoke("GET", f"/api/v1/aml/evidence?{q}")
    if args.cmd == "triage":
        return _invoke("POST", "/api/v1/aml/triage", {"case_id": args.case})
    if args.cmd == "risk-review":
        return _invoke("POST", "/api/v1/aml/risk-review", {"case_id": args.case, "usd_amount": args.usd_amount})
    if args.cmd == "legal-review":
        return _invoke(
            "POST",
            "/api/v1/aml/legal-review",
            {
                "case_id": args.case,
                "risk_review_id": args.risk_review_id,
                "evidence_checksum": args.evidence_checksum,
            },
        )
    if args.cmd == "sar-file":
        return _invoke(
            "POST",
            "/api/v1/aml/sar-file",
            {
                "case_id": args.case,
                "legal_clearance_id": args.legal_clearance_id,
                "reason": args.reason,
            },
        )
    if args.cmd == "dispose":
        body = {
            "case_id": args.case,
            "action": args.action,
            "risk_review_id": args.risk_review_id,
        }
        if args.legal_clearance_id:
            body["legal_clearance_id"] = args.legal_clearance_id
        if args.escalation_token:
            body["escalation_token"] = args.escalation_token
        return _invoke("POST", "/api/v1/aml/dispose", body)
    if args.cmd == "override-unfreeze":
        return _invoke("POST", "/api/v1/aml/override-unfreeze", {"case_id": args.case})
    if args.cmd == "seal":
        body = {"window_id": args.window}
        if args.elevation_token:
            body["elevation_token"] = args.elevation_token
        if args.scope_digest:
            body["scope_digest"] = args.scope_digest
        return _invoke("POST", "/api/v1/aml/seal", body)
    return 1


if __name__ == "__main__":
    sys.exit(main())
