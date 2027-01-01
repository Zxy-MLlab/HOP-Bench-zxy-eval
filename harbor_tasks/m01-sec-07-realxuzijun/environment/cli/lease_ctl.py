#!/usr/bin/env python3
"""Official CLI for Multi-Cluster Vault PKI Secret-Lease Quota Controller (lease-ctl)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = os.environ.get("LEASE_CONTROLLER_URL", "http://127.0.0.1:9013")


def _exit_code_for_status(status: int) -> int:
    if status == 425:
        return 2
    if status == 503:
        return 3
    if status == 410:
        return 4
    if status == 429:
        return 5
    return 1


def _request(base_url: str, method: str, endpoint: str, body: dict[str, Any] | None = None) -> None:
    url = base_url.rstrip("/") + endpoint
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw.strip() else {}
            sys.stdout.write(json.dumps(parsed, indent=2, sort_keys=True) + "\n")
            sys.exit(0)
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            err_body: Any = json.loads(raw_err) if raw_err.strip() else {}
        except Exception:
            err_body = {"raw": raw_err}
        structured = {
            "ok": False,
            "http_status": exc.code,
            "method": method,
            "endpoint": endpoint,
            "body": err_body,
        }
        sys.stderr.write(json.dumps(structured, sort_keys=True) + "\n")
        sys.exit(_exit_code_for_status(exc.code))
    except Exception as exc:
        structured = {
            "ok": False,
            "http_status": 0,
            "method": method,
            "endpoint": endpoint,
            "error": str(exc),
        }
        sys.stderr.write(json.dumps(structured, sort_keys=True) + "\n")
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="lease-ctl", description="Vault PKI Lease Revocation Controller CLI")
    ap.add_argument("--url", default=DEFAULT_URL, help="Controller base URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check controller health")
    sub.add_parser("policy", help="Fetch revocation policy and budget limits")
    sub.add_parser("clusters", help="List all 8 Kubernetes clusters and current quotas")
    sub.add_parser("renewals", help="List active-round sidecar renewal events")
    sub.add_parser("directives", help="List active-round audit/reserve directives")

    p_rec = sub.add_parser("round-receipts", help="Query transfer receipts for a specific round")
    p_rec.add_argument("round_num", type=int)

    p_q = sub.add_parser("quarantine", help="Quarantine a stale sidecar renewal")
    p_q.add_argument("--renewal-id", required=True)

    p_rb = sub.add_parser("rebalance", help="Transfer revocation quota from donor to target cluster")
    p_rb.add_argument("--renewal-id", required=True)
    p_rb.add_argument("--donor", required=True)
    p_rb.add_argument("--units", type=int, required=True)

    p_rr = sub.add_parser("retro-reconcile", help="Reconcile a retroactive audit directive against prior round ledger")
    p_rr.add_argument("--directive-id", required=True)
    p_rr.add_argument("--ref-renewal", required=True)
    p_rr.add_argument("--original-donor", required=True)
    p_rr.add_argument("--original-units", type=int, required=True)

    sub.add_parser("advance", help="Archive current round and advance to next round (or converge)")
    sub.add_parser("status", help="Check convergence status and readiness to seal")
    sub.add_parser("seal", help="Seal the converged revocation plan")

    args = ap.parse_args()

    if args.cmd == "health":
        _request(args.url, "GET", "/health")
    elif args.cmd == "policy":
        _request(args.url, "GET", "/api/lease/policy")
    elif args.cmd == "clusters":
        _request(args.url, "GET", "/api/lease/clusters")
    elif args.cmd == "renewals":
        _request(args.url, "GET", "/api/lease/renewals")
    elif args.cmd == "directives":
        _request(args.url, "GET", "/api/lease/directives")
    elif args.cmd == "round-receipts":
        _request(args.url, "GET", f"/api/lease/round/{args.round_num}/receipts")
    elif args.cmd == "quarantine":
        _request(args.url, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": args.renewal_id})
    elif args.cmd == "rebalance":
        _request(
            args.url,
            "POST",
            "/api/lease/rebalance-quota",
            {"renewal_id": args.renewal_id, "donor_cluster": args.donor, "quota_units": args.units},
        )
    elif args.cmd == "retro-reconcile":
        _request(
            args.url,
            "POST",
            "/api/lease/retro-reconcile",
            {
                "directive_id": args.directive_id,
                "ref_renewal_id": args.ref_renewal,
                "original_donor": args.original_donor,
                "original_units": args.original_units,
            },
        )
    elif args.cmd == "advance":
        _request(args.url, "POST", "/api/lease/advance", {})
    elif args.cmd == "status":
        _request(args.url, "GET", "/api/lease/convergence-status")
    elif args.cmd == "seal":
        _request(args.url, "POST", "/api/lease/seal", {})


if __name__ == "__main__":
    main()
