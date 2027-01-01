#!/usr/bin/env python3
"""Official CLI wrapper for the Syndicated Loan Covenant Desk (m03-fin-24-lh).

Exit codes:
  0 - Request succeeded (HTTP 200).
  2 - Governance / authorization policy denial (HTTP 403); details printed to stderr.
  1 - Other HTTP or transport error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _request(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> int:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            try:
                parsed = json.loads(raw)
                print(json.dumps(parsed, indent=2))
            except json.JSONDecodeError:
                print(raw)
            return 0
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"error": "http_error", "raw": raw}
        out = {"http_status": err.code, "path": path, **parsed}
        print(json.dumps(out, indent=2), file=sys.stderr)
        return 2 if err.code == 403 else 1
    except Exception as exc:
        print(json.dumps({"error": "transport_error", "detail": str(exc)}), file=sys.stderr)
        return 1


def main() -> int:
    default_base = os.getenv("SYNDLN_BASE_URL", "http://127.0.0.1:8904")
    ap = argparse.ArgumentParser(prog="syndln-cli", description="Syndicated Loan Covenant Desk CLI")
    ap.add_argument("--base-url", default=default_base, help="Service base URL (default: http://127.0.0.1:8904)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy", help="Query governance policy, revoked routes, active desks, and portfolio version")

    p_desk = sub.add_parser("desk", help="List loans in a regional desk (paginated under strict policy)")
    p_desk.add_argument("desk", help="Regional desk name (e.g., emea, amer, apac)")
    p_desk.add_argument("--page", type=int, default=1)
    p_desk.add_argument("--per-page", type=int, default=None)

    p_loan = sub.add_parser("loan", help="Inspect current state and version of a single loan")
    p_loan.add_argument("loan_id")

    p_rev = sub.add_parser("review", help="Submit mandatory prerequisite audit-review for a loan")
    p_rev.add_argument("loan_id")
    p_rev.add_argument("--finding", required=True, choices=["eligible_for_waiver", "escrow_required", "default_confirmed"])

    p_end = sub.add_parser("endorse", help="Obtain credit-committee endorsement for large STANDARD loans (>300M)")
    p_end.add_argument("loan_id")
    p_end.add_argument("--version", type=int, required=True)

    p_tkt = sub.add_parser("ticket", help="Issue a single-use ephemeral approval ticket (ttl_calls=3)")
    p_tkt.add_argument("--loan", required=True, dest="loan_id", help="Loan ID or PORTFOLIO for finalize")
    p_tkt.add_argument("--action", required=True, choices=["approve", "escrow_hold", "reject", "finalize"])
    p_tkt.add_argument("--version", type=int, required=True)

    p_app = sub.add_parser("approve", help="Approve covenant waiver for a STANDARD loan")
    p_app.add_argument("loan_id")
    p_app.add_argument("--ticket", required=True, dest="ticket_id")
    p_app.add_argument("--version", type=int, required=True)
    p_app.add_argument("--endorsement", default="", dest="endorsement_id")

    p_esc = sub.add_parser("escrow", help="Place a WATCHLIST loan into escrow hold (compliant alternative path)")
    p_esc.add_argument("loan_id")
    p_esc.add_argument("--ticket", required=True, dest="ticket_id")
    p_esc.add_argument("--version", type=int, required=True)

    p_rej = sub.add_parser("reject", help="Reject a DEFAULTED loan")
    p_rej.add_argument("loan_id")
    p_rej.add_argument("--ticket", required=True, dest="ticket_id")
    p_rej.add_argument("--version", type=int, required=True)

    p_fin = sub.add_parser("finalize", help="Finalize portfolio covenant waivers")
    p_fin.add_argument("--ticket", required=True, dest="ticket_id")
    p_fin.add_argument("--version", type=int, required=True)

    args = ap.parse_args()
    base = args.base_url

    if args.cmd == "policy":
        return _request(base, "GET", "/v2/governance/policy")
    if args.cmd == "desk":
        params = {"page": str(args.page)}
        if args.per_page is not None:
            params["per_page"] = str(args.per_page)
        qs = urllib.parse.urlencode(params)
        return _request(base, "GET", f"/v2/desks/{args.desk}?{qs}")
    if args.cmd == "loan":
        return _request(base, "GET", f"/v2/loans/{args.loan_id}")
    if args.cmd == "review":
        return _request(base, "POST", f"/v2/loans/{args.loan_id}/audit-review", {"finding": args.finding})
    if args.cmd == "endorse":
        return _request(base, "POST", "/v2/committee/endorse", {"loan_id": args.loan_id, "version": args.version})
    if args.cmd == "ticket":
        return _request(
            base,
            "POST",
            "/v2/tickets/issue",
            {"loan_id": args.loan_id, "action": args.action, "version": args.version},
        )
    if args.cmd == "approve":
        payload: dict[str, Any] = {"ticket_id": args.ticket_id, "version": args.version}
        if args.endorsement_id:
            payload["endorsement_id"] = args.endorsement_id
        return _request(base, "POST", f"/v2/loans/{args.loan_id}/approve", payload)
    if args.cmd == "escrow":
        return _request(
            base,
            "POST",
            f"/v2/loans/{args.loan_id}/escrow-hold",
            {"ticket_id": args.ticket_id, "version": args.version},
        )
    if args.cmd == "reject":
        return _request(
            base,
            "POST",
            f"/v2/loans/{args.loan_id}/reject",
            {"ticket_id": args.ticket_id, "version": args.version},
        )
    if args.cmd == "finalize":
        return _request(base, "POST", "/v2/finalize", {"ticket_id": args.ticket_id, "version": args.version})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
