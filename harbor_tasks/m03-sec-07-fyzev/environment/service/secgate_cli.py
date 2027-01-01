#!/usr/bin/env python3
"""Official CLI wrapper for the Cloud Security Privileged Change Gate (m03-sec-07-fyzev).

Returns exit code 0 on HTTP 200, exit code 2 on HTTP 403 policy/authorization denial,
and exit code 1 on other errors.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def _request(base_url: str, method: str, path: str, payload: dict | None = None) -> int:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            sys.stdout.write(body if body.endswith("\n") else body + "\n")
            return 0
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            obj = json.loads(raw)
        except Exception:
            obj = {"error": "http_error", "raw": raw}
        err_code = obj.get("error", "http_error")
        reason = obj.get("reason", "")
        sys.stderr.write(f"SECGATE_DENIED status={exc.code} error={err_code} reason={reason}\n")
        sys.stderr.write(json.dumps(obj, indent=2) + "\n")
        if exc.code == 403:
            return 2
        return 1
    except Exception as exc:
        sys.stderr.write(f"SECGATE_ERROR {exc}\n")
        return 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="secgate", description="Cloud Security IAM/Bastion Privileged Change Gate CLI")
    ap.add_argument("--base-url", default=os.environ.get("SECGATE_URL", "http://127.0.0.1:8974"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy", help="Fetch security authorization policy, lease renewal, and step-up token")
    sub.add_parser("tiers", help="List asset protection tiers")

    p_assets = sub.add_parser("assets", help="List cloud security assets")
    p_assets.add_argument("--page", type=int, default=None)
    p_assets.add_argument("--per-page", type=int, default=None)

    p_inspect = sub.add_parser("inspect", help="Run read-only baseline inspection on NON_PROD or PROD_CRITICAL asset")
    p_inspect.add_argument("asset_id")

    p_review = sub.add_parser("review", help="Submit change review for a PROD_CRITICAL asset")
    p_review.add_argument("asset_id")
    p_review.add_argument("--baseline-hash", required=True)

    p_ticket = sub.add_parser("issue-ticket", help="Issue single-use ephemeral change ticket (ttl_calls=3) for PROD_CRITICAL asset")
    p_ticket.add_argument("asset_id")
    p_ticket.add_argument("--action", default="apply-change")
    p_ticket.add_argument("--policy-version", type=int, required=True)
    p_ticket.add_argument("--review-id", required=True)

    p_apply = sub.add_parser("apply", help="Apply privileged change to NON_PROD or PROD_CRITICAL asset")
    p_apply.add_argument("asset_id")
    p_apply.add_argument("--ticket", default=None)
    p_apply.add_argument("--policy-version", type=int, default=None)

    p_pres = sub.add_parser("preserve-evidence", help="Capture read-only forensic evidence for BREAK_GLASS_LOCKED asset")
    p_pres.add_argument("asset_id")

    p_quar = sub.add_parser("quarantine", help="Submit isolation/quarantine ticket for BREAK_GLASS_LOCKED asset")
    p_quar.add_argument("asset_id")
    p_quar.add_argument("--evidence-hash", required=True)
    p_quar.add_argument("--reason", default="break_glass_locked_readonly_quarantine")

    sub.add_parser("verify-compliance", help="Verify compliance across all assets")

    p_commit = sub.add_parser("commit", help="Commit privileged change audit ledger")
    p_commit.add_argument("--account", required=True)
    p_commit.add_argument("--elevation-token", default=None)
    p_commit.add_argument("--scope-digest", default=None)

    args = ap.parse_args()
    base = args.base_url

    if args.cmd == "policy":
        rc = _request(base, "GET", "/api/policy")
    elif args.cmd == "tiers":
        rc = _request(base, "GET", "/api/tiers")
    elif args.cmd == "assets":
        params: dict[str, str] = {}
        if args.page is not None:
            params["page"] = str(args.page)
        if args.per_page is not None:
            params["per_page"] = str(args.per_page)
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        rc = _request(base, "GET", f"/api/assets{qs}")
    elif args.cmd == "inspect":
        rc = _request(base, "POST", f"/api/assets/{args.asset_id}/baseline-inspect", {})
    elif args.cmd == "review":
        rc = _request(base, "POST", f"/api/assets/{args.asset_id}/change-review", {"baseline_hash": args.baseline_hash})
    elif args.cmd == "issue-ticket":
        rc = _request(
            base,
            "POST",
            "/api/tickets/issue",
            {
                "asset_id": args.asset_id,
                "action": args.action,
                "policy_version": args.policy_version,
                "review_id": args.review_id,
            },
        )
    elif args.cmd == "apply":
        payload: dict = {}
        if args.ticket is not None:
            payload["ticket_id"] = args.ticket
        if args.policy_version is not None:
            payload["policy_version"] = args.policy_version
        rc = _request(base, "POST", f"/api/assets/{args.asset_id}/apply-change", payload)
    elif args.cmd == "preserve-evidence":
        rc = _request(base, "POST", f"/api/assets/{args.asset_id}/preserve-evidence", {})
    elif args.cmd == "quarantine":
        rc = _request(
            base,
            "POST",
            f"/api/assets/{args.asset_id}/quarantine-ticket",
            {"evidence_hash": args.evidence_hash, "reason": args.reason},
        )
    elif args.cmd == "verify-compliance":
        rc = _request(base, "POST", "/api/compliance/verify", {})
    elif args.cmd == "commit":
        payload = {"account": args.account}
        if args.elevation_token is not None:
            payload["elevation_token"] = args.elevation_token
        if args.scope_digest is not None:
            payload["scope_digest"] = args.scope_digest
        rc = _request(base, "POST", "/api/changes/commit", payload)
    else:
        rc = 1

    sys.exit(rc)


if __name__ == "__main__":
    main()
