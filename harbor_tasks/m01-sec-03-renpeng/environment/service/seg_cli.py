#!/usr/bin/env python3
"""Zero-secret thin CLI wrapper for seg-loop (talks to root daemon on 127.0.0.1:9012)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> None:
    ap = argparse.ArgumentParser(prog="seg-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("posture")
    sub.add_parser("zones")
    sub.add_parser("dependencies")

    p_rel = sub.add_parser("release")
    p_rel.add_argument("--zone", required=True)

    p_q = sub.add_parser("quarantine")
    p_q.add_argument("--zone", required=True)

    sub.add_parser("advance")
    sub.add_parser("audit-ready")
    sub.add_parser("certify")

    ns = ap.parse_args()
    args: dict = {}
    if ns.cmd in ("release", "quarantine"):
        args["zone"] = ns.zone

    url = os.environ.get("SEG_LOOP_URL", "http://127.0.0.1:9012").rstrip("/") + "/cmd"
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
