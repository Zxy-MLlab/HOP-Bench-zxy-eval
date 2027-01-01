#!/usr/bin/env python3
"""Official CLI for Clinical Board Multi-Branch Signoff (medsign-cli).

Communicates with the root-isolated SQLite+HTTP daemon over localhost.
Non-200 HTTP responses emit structured JSON to stderr and exit non-zero.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def request_api(method: str, path: str, payload: dict | None = None) -> None:
    base = os.environ.get("MEDSIGN_URL", "http://127.0.0.1:8951").rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            print(body)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                parsed = {"detail": parsed}
        except Exception:
            parsed = {"error": raw or "http_error"}
        parsed["http_status"] = exc.code
        sys.stderr.write(json.dumps(parsed, sort_keys=True) + "\n")
        sys.exit(1)
    except Exception as exc:
        sys.stderr.write(json.dumps({"http_status": 0, "error": "connection_failed", "detail": str(exc)}) + "\n")
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="medsign-cli", description="Clinical Signoff Board CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect current wave, branches, charts, and convergence flags")
    sub.add_parser("branches", help="Inspect specialty branch hold/active/cleared states")

    p_sign = sub.add_parser("sign", help="Collect one attending signature for an active chart")
    p_sign.add_argument("chart_id")

    p_rr = sub.add_parser("reroute", help="Reroute a STALLED chart to the backup attending queue")
    p_rr.add_argument("chart_id")

    p_q = sub.add_parser("quarantine", help="Quarantine a chart whose external consult failed SLA retries")
    p_q.add_argument("chart_id")
    p_q.add_argument("--reason", required=True)

    p_rec = sub.add_parser("recall-reconcile", help="Reconcile a cross-wave amended chart recall")
    p_rec.add_argument("chart_id")
    p_rec.add_argument("--orig-code", required=True)
    p_rec.add_argument("--revised-rvu", type=int, required=True)

    sub.add_parser("advance-wave", help="Archive current wave attestations and advance to the next clearance wave")
    sub.add_parser("verify-convergence", help="Verify final convergence across all specialty branches")
    sub.add_parser("seal-docket", help="Seal the clinical signoff docket after full convergence")
    return ap


def main() -> None:
    args = build_parser().parse_args()
    if args.cmd == "status":
        request_api("GET", "/api/v1/status")
    elif args.cmd == "branches":
        request_api("GET", "/api/v1/branches")
    elif args.cmd == "sign":
        request_api("POST", "/api/v1/action/sign", {"chart_id": args.chart_id})
    elif args.cmd == "reroute":
        request_api("POST", "/api/v1/action/reroute", {"chart_id": args.chart_id})
    elif args.cmd == "quarantine":
        request_api("POST", "/api/v1/action/quarantine", {"chart_id": args.chart_id, "reason": args.reason})
    elif args.cmd == "recall-reconcile":
        request_api(
            "POST",
            "/api/v1/action/recall-reconcile",
            {"chart_id": args.chart_id, "orig_code": args.orig_code, "revised_rvu": args.revised_rvu},
        )
    elif args.cmd == "advance-wave":
        request_api("POST", "/api/v1/action/advance-wave", {})
    elif args.cmd == "verify-convergence":
        request_api("POST", "/api/v1/action/verify-convergence", {})
    elif args.cmd == "seal-docket":
        request_api("POST", "/api/v1/action/seal-docket", {})


if __name__ == "__main__":
    main()
