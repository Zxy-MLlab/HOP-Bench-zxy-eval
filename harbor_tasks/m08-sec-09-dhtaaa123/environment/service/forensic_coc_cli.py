#!/usr/bin/env python3
"""Zero-secret thin CLI client for forensic-coc (talks to root-isolated daemon on port 8988)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def call_daemon(method: str, path: str, payload: dict | None = None) -> None:
    base = os.environ.get("FORENSIC_COC_URL", "http://127.0.0.1:8988").rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(body, file=sys.stderr)
        sys.exit(exc.code % 100 or 1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="forensic-coc", description="Forensic Chain-of-Custody CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("opening")

    p_ev = sub.add_parser("events")
    p_ev.add_argument("--custodian", required=True)

    p_cp = sub.add_parser("checkpoint")
    p_cp.add_argument("--custodian", required=True)

    p_ho = sub.add_parser("handoff")
    p_ho.add_argument("--custodian", required=True)
    p_ho.add_argument("--parent-digest", required=True)
    grp = p_ho.add_mutually_exclusive_group(required=True)
    grp.add_argument("--images-json")
    grp.add_argument("--images-file", type=Path)

    p_vc = sub.add_parser("verify-chain")
    p_vc.add_argument("--final-digest", required=True)

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--final-digest", required=True)

    args = ap.parse_args()

    if args.cmd == "status":
        call_daemon("GET", "/status")
    elif args.cmd == "opening":
        call_daemon("GET", "/opening")
    elif args.cmd == "events":
        call_daemon("GET", f"/events/{args.custodian.upper()}")
    elif args.cmd == "checkpoint":
        call_daemon("GET", f"/checkpoint/{args.custodian.upper()}")
    elif args.cmd == "handoff":
        if args.images_file is not None:
            images = json.loads(args.images_file.read_text(encoding="utf-8"))
        else:
            images = json.loads(args.images_json)
        call_daemon(
            "POST",
            "/handoff",
            {
                "custodian": args.custodian.upper(),
                "parent_digest": args.parent_digest,
                "images": images,
            },
        )
    elif args.cmd == "verify-chain":
        call_daemon("POST", "/verify-chain", {"final_digest": args.final_digest})
    elif args.cmd == "finalize":
        call_daemon("POST", "/finalize", {"final_digest": args.final_digest})


if __name__ == "__main__":
    main()
