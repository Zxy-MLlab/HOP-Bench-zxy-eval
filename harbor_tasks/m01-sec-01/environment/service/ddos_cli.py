#!/usr/bin/env python3
"""Zero-secret thin CLI wrapper for ddos-loop (talks to root daemon on 127.0.0.1:9010)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> None:
    ap = argparse.ArgumentParser(prog="ddos-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("prefixes")
    sub.add_parser("shifts")

    p_rec = sub.add_parser("reclaim")
    p_rec.add_argument("--prefix", required=True)
    p_rec.add_argument("--gbps", type=int, required=True)

    p_asg = sub.add_parser("assign")
    p_asg.add_argument("--prefix", required=True)
    p_asg.add_argument("--gbps", type=int, required=True)

    sub.add_parser("advance")
    sub.add_parser("check-convergence")
    sub.add_parser("seal")

    ns = ap.parse_args()
    args: dict = {}
    if ns.cmd in ("reclaim", "assign"):
        args["prefix"] = ns.prefix
        args["gbps"] = ns.gbps

    url = os.environ.get("DDOS_LOOP_URL", "http://127.0.0.1:9010").rstrip("/") + "/cmd"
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
