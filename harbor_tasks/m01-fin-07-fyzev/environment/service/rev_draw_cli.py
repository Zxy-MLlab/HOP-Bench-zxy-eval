#!/usr/bin/env python3
"""Zero-secret thin CLI wrapper for rev-draw (talks to root-isolated daemon on 127.0.0.1:9004)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> None:
    ap = argparse.ArgumentParser(prog="rev-draw")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("facility")
    sub.add_parser("lenders")
    sub.add_parser("events")
    p_cb = sub.add_parser("clawback")
    p_cb.add_argument("--lender", required=True)
    p_re = sub.add_parser("reallocate")
    p_re.add_argument("--lender", required=True)
    p_re.add_argument("--amount", type=int, required=True)
    sub.add_parser("advance")
    sub.add_parser("verify")
    sub.add_parser("finalize")

    ns = ap.parse_args()
    args = {}
    if ns.cmd == "clawback":
        args["lender"] = ns.lender
    elif ns.cmd == "reallocate":
        args["lender"] = ns.lender
        args["amount"] = ns.amount

    url = os.environ.get("REV_DRAW_URL", "http://127.0.0.1:9004").rstrip("/") + "/cmd"
    payload = json.dumps({"cmd": ns.cmd, "args": args}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8"))
        sys.exit(1)


if __name__ == "__main__":
    main()
