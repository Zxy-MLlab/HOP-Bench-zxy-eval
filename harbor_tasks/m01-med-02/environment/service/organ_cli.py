#!/usr/bin/env python3
"""Zero-secret thin CLI wrapper for organ-loop (talks to root-isolated daemon on 127.0.0.1:9006)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> None:
    ap = argparse.ArgumentParser(prog="organ-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("match-info")
    sub.add_parser("centers")
    sub.add_parser("declines")
    p_dec = sub.add_parser("record-decline")
    p_dec.add_argument("--organ", required=True)
    p_cas = sub.add_parser("cascade")
    p_cas.add_argument("--organ", required=True)
    p_cas.add_argument("--center", required=True)
    p_cas.add_argument("--candidate", required=True)
    sub.add_parser("advance")
    sub.add_parser("verify-match")
    sub.add_parser("lock-allocation")

    ns = ap.parse_args()
    args = {}
    if ns.cmd == "record-decline":
        args["organ"] = ns.organ
    elif ns.cmd == "cascade":
        args["organ"] = ns.organ
        args["center"] = ns.center
        args["candidate"] = ns.candidate

    url = os.environ.get("ORGAN_LOOP_URL", "http://127.0.0.1:9006").rstrip("/") + "/cmd"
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
