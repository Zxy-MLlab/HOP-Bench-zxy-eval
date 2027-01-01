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
    sub.add_parser("history")
    p_cb = sub.add_parser("clawback")
    p_cb.add_argument("--lender", required=True)
    p_ov = sub.add_parser("override-adjust")
    p_ov.add_argument("--override-id", required=True)
    p_ov.add_argument("--lender", required=True)
    p_ov.add_argument("--refund-usd", type=int, required=True)
    p_re = sub.add_parser("reallocate")
    p_re.add_argument("--lender", required=True)
    p_re.add_argument("--amount", type=int, required=True)
    p_adv = sub.add_parser("advance")
    p_adv.add_argument("--commit-sha", default="", help="40-hex Git commit SHA recording rounds/round_<N>_ledger.json")
    sub.add_parser("verify")
    sub.add_parser("finalize")

    ns = ap.parse_args()
    args: dict = {}
    if ns.cmd == "clawback":
        args["lender"] = ns.lender
    elif ns.cmd == "override-adjust":
        args["override_id"] = ns.override_id
        args["lender"] = ns.lender
        args["refund_usd"] = ns.refund_usd
    elif ns.cmd == "reallocate":
        args["lender"] = ns.lender
        args["amount"] = ns.amount
    elif ns.cmd == "advance":
        args["commit_sha"] = ns.commit_sha

    url = os.environ.get("REV_DRAW_URL", "http://127.0.0.1:9004").rstrip("/") + "/cmd"
    payload = json.dumps({"cmd": ns.cmd, "args": args}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        print(raw)
        sys.stderr.write(f"HTTP {e.code}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
