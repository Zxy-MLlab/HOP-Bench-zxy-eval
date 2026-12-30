#!/usr/bin/env python3
"""Zero-secret thin CLI client (/usr/local/bin/soc-loop) for m01-sec-16-fyzev."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call_rpc(cmd: str, args: dict) -> int:
    base = os.environ.get("SOC_LOOP_URL", "http://127.0.0.1:9014")
    payload = json.dumps({"cmd": cmd, "args": args}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/rpc", data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8").strip())
            return 0
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8").strip())
        return 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="soc-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("shift-info")
    sub.add_parser("pods")
    sub.add_parser("fp-queue")

    p_d = sub.add_parser("dismiss-fp")
    p_d.add_argument("--fp", required=True)

    p_r = sub.add_parser("reassign-capacity")
    p_r.add_argument("--fp", required=True)
    p_r.add_argument("--from-pod", required=True)
    p_r.add_argument("--to-pod", required=True)
    p_r.add_argument("--slots", type=int, required=True)

    sub.add_parser("advance")
    sub.add_parser("verify-queue")
    sub.add_parser("close-shift")

    ns = ap.parse_args()
    args = {k: v for k, v in vars(ns).items() if k != "cmd"}
    sys.exit(call_rpc(ns.cmd, args))


if __name__ == "__main__":
    main()
