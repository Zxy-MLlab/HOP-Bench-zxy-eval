#!/usr/bin/env python3
"""Official CLI for the Multi-Currency Collateral Waterfall Clearing Engine."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = os.environ.get("DISPUTE_URL", "http://127.0.0.1:8794").rstrip("/")

EXIT_CODE_MAP: dict[int, int] = {
    202: 22,
    409: 9,
    410: 10,
    425: 25,
    429: 29,
    503: 53,
}


def invoke_api(method: str, path: str, body: dict[str, Any] | None = None, base_url: str = DEFAULT_URL) -> int:
    url = base_url + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
            remaining = resp.headers.get("X-Pool-Calls-Remaining")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
        remaining = exc.headers.get("X-Pool-Calls-Remaining") if exc.headers else None
    except Exception as exc:
        err_obj = {"http_status": 0, "error": "connection_failed", "detail": str(exc)}
        sys.stderr.write(json.dumps(err_obj, sort_keys=True) + "\n")
        return 2

    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except Exception:
        parsed = {"raw": raw}

    if status == 200:
        sys.stdout.write(json.dumps(parsed, indent=2, sort_keys=True) + "\n")
        return 0

    err_payload: dict[str, Any] = {
        "http_status": status,
        "endpoint": f"{method} {path}",
        "response": parsed,
    }
    if remaining is not None:
        err_payload["calls_remaining"] = int(remaining) if remaining.isdigit() else remaining
    sys.stderr.write(json.dumps(err_payload, sort_keys=True) + "\n")
    return EXIT_CODE_MAP.get(status, 1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="waterfall-cli", description="Collateral Waterfall Clearing CLI")
    p.add_argument("--url", default=DEFAULT_URL, help="Clearing service base URL")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")
    sub.add_parser("fx")
    sub.add_parser("merchants")
    sub.add_parser("claims")

    ev = sub.add_parser("events")
    ev.add_argument("--wave", type=int, required=True)

    tx = sub.add_parser("tx")
    tx.add_argument("--id", required=True, dest="tx_id")

    f = sub.add_parser("fund")
    f.add_argument("--claim", required=True)
    f.add_argument("--usd", type=int, required=True)

    df = sub.add_parser("defer")
    df.add_argument("--claim", required=True)

    uw = sub.add_parser("unwind")
    uw.add_argument("--claim", required=True)

    rp = sub.add_parser("reprice")
    rp.add_argument("--claim", required=True)
    rp.add_argument("--usd", type=int, required=True)

    cn = sub.add_parser("cancel")
    cn.add_argument("--claim", required=True)

    vc = sub.add_parser("verify-collateral")
    vc.add_argument("--merchant", required=True)

    qr = sub.add_parser("quarantine")
    qr.add_argument("--merchant", required=True)

    sub.add_parser("check-invariants")
    sub.add_parser("rail-poll")

    rr = sub.add_parser("rail-reroute")
    rr.add_argument("--rail", required=True)

    cc = sub.add_parser("close-cutoff")
    cc.add_argument("--wave", type=int, required=True)

    sub.add_parser("finalize")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    base = args.url.rstrip("/")
    c = args.cmd
    if c == "health":
        return invoke_api("GET", "/health", base_url=base)
    if c == "fx":
        return invoke_api("GET", "/api/fx_rates", base_url=base)
    if c == "merchants":
        return invoke_api("GET", "/api/merchants", base_url=base)
    if c == "claims":
        return invoke_api("GET", "/api/claims", base_url=base)
    if c == "events":
        return invoke_api("GET", f"/api/events?wave={args.wave}", base_url=base)
    if c == "tx":
        return invoke_api("GET", f"/api/tx/{args.tx_id}", base_url=base)
    if c == "fund":
        return invoke_api("POST", f"/api/claims/{args.claim}/fund", {"usd_cents": args.usd}, base_url=base)
    if c == "defer":
        return invoke_api("POST", f"/api/claims/{args.claim}/defer", {}, base_url=base)
    if c == "unwind":
        return invoke_api("POST", f"/api/claims/{args.claim}/unwind", {}, base_url=base)
    if c == "reprice":
        return invoke_api("POST", f"/api/claims/{args.claim}/reprice", {"usd_cents": args.usd}, base_url=base)
    if c == "cancel":
        return invoke_api("POST", f"/api/claims/{args.claim}/cancel", {}, base_url=base)
    if c == "verify-collateral":
        return invoke_api("POST", f"/api/merchants/{args.merchant}/verify_collateral", {}, base_url=base)
    if c == "quarantine":
        return invoke_api("POST", f"/api/merchants/{args.merchant}/quarantine_collateral", {}, base_url=base)
    if c == "check-invariants":
        return invoke_api("POST", "/api/clearing/check_invariants", {}, base_url=base)
    if c == "rail-poll":
        return invoke_api("POST", "/api/rails/poll", {}, base_url=base)
    if c == "rail-reroute":
        return invoke_api("POST", "/api/rails/reroute", {"rail": args.rail}, base_url=base)
    if c == "close-cutoff":
        return invoke_api("POST", f"/api/cutoffs/{args.wave}/close", {}, base_url=base)
    if c == "finalize":
        return invoke_api("POST", "/api/cutoffs/final", {}, base_url=base)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
