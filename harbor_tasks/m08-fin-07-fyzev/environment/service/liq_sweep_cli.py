#!/usr/bin/env python3
"""Zero-secret thin CLI client for Clearinghouse Liquidity Sweep (liq-sweep)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call_daemon(method: str, path: str, payload: dict | None = None) -> None:
    base = os.environ.get("LIQ_SWEEP_URL", "http://127.0.0.1:8977").rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"), file=sys.stderr)
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="liq-sweep")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("opening")

    pw = sub.add_parser("window")
    pw.add_argument("--window", required=True)

    pc = sub.add_parser("checkpoint")
    pc.add_argument("--window", required=True)

    ph = sub.add_parser("handoff")
    ph.add_argument("--balances-json", required=True)
    ph.add_argument("--parent-digest", default="")

    px = sub.add_parser("close")
    px.add_argument("--final-digest", required=True)

    args = ap.parse_args()
    if args.cmd == "opening":
        call_daemon("GET", "/opening")
    elif args.cmd == "window":
        call_daemon("GET", f"/window/{args.window.upper()}")
    elif args.cmd == "checkpoint":
        call_daemon("GET", f"/checkpoint/{args.window.upper()}")
    elif args.cmd == "handoff":
        body = {"liquidity_usd": json.loads(args.balances_json)}
        if args.parent_digest:
            body["parent_digest"] = args.parent_digest
        call_daemon("POST", "/handoff", body)
    elif args.cmd == "close":
        call_daemon("POST", "/close", {"final_digest": args.final_digest})


if __name__ == "__main__":
    main()
