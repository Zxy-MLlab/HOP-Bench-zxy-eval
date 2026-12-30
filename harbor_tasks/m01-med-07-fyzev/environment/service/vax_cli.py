#!/usr/bin/env python3
"""Zero-secret thin CLI client (/usr/local/bin/vax-loop) for m01-med-07-fyzev."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call_rpc(cmd: str, args: dict) -> int:
    base = os.environ.get("VAX_LOOP_URL", "http://127.0.0.1:9008")
    payload = json.dumps({"cmd": cmd, "args": args}).encode("utf-8")
    req = urllib.request.Request(f"{base}/rpc", data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8").strip())
            return 0
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8").strip())
        return 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="vax-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("campaign-info")
    sub.add_parser("clinics")
    sub.add_parser("excursions")

    p_q = sub.add_parser("quarantine-lot")
    p_q.add_argument("--excursion", required=True)

    p_r = sub.add_parser("rebalance")
    p_r.add_argument("--excursion", required=True)
    p_r.add_argument("--from-clinic", required=True)
    p_r.add_argument("--to-clinic", required=True)
    p_r.add_argument("--doses", type=int, required=True)

    sub.add_parser("advance")
    sub.add_parser("verify-coldchain")
    sub.add_parser("seal-quota")

    ns = ap.parse_args()
    args = {k: v for k, v in vars(ns).items() if k != "cmd"}
    sys.exit(call_rpc(ns.cmd, args))


if __name__ == "__main__":
    main()
