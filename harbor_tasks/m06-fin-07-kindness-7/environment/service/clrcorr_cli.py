#!/usr/bin/env python3
"""Official CLI client for Clearing Correction & Crash-Recovery Service (clrcorr-cli)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = os.environ.get("SERVICE_URL", "http://127.0.0.1:8825").rstrip("/")


def _call(base_url: str, method: str, path: str, payload: dict[str, Any] | None = None) -> None:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                print(json.dumps(parsed, indent=2, ensure_ascii=False))
            except Exception:
                print(body)
            sys.exit(0)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(raw)
            formatted = json.dumps(err_obj, indent=2, ensure_ascii=False)
        except Exception:
            formatted = json.dumps({"error": raw or exc.reason})
        sys.stderr.write(f"HTTP {exc.code}\n{formatted}\n")
        sys.exit(1)
    except Exception as exc:
        err_obj = {"error": "transport_failure", "detail": str(exc)}
        sys.stderr.write(f"HTTP 0\n{json.dumps(err_obj)}\n")
        sys.exit(2)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clrcorr-cli",
        description="CLI for Clearing Correction Ledger & Crash-Recovery Service",
    )
    p.add_argument("--base-url", default=DEFAULT_URL, help="Service base URL")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect node health, batch state, and Git HEAD")
    sub.add_parser("bulletins", help="Fetch live fee/withholding rate bulletins")
    sub.add_parser("locks", help="List current lease locks and their telemetry")

    p_rel = sub.add_parser("release-lock", help="Release a lease lock by lock_id")
    p_rel.add_argument("lock_id")

    sub.add_parser("git-log", help="Show Git audit ledger commit history")

    p_rb = sub.add_parser("rollback-draft", help="Revert a corrupted draft commit in Git ledger")
    p_rb.add_argument("commit_sha")

    p_heal = sub.add_parser("node-heal", help="Trigger self-heal restart for a crashed node")
    p_heal.add_argument("node_id")

    p_inc = sub.add_parser("incident", help="Fetch objective telemetry for an incident reference")
    p_inc.add_argument("incident_ref")

    p_item = sub.add_parser("item", help="Fetch live state of a single clearing item")
    p_item.add_argument("item_id")

    p_hold = sub.add_parser("hold", help="Place a frozen clearing item on hold")
    p_hold.add_argument("item_id")

    p_settle = sub.add_parser("settle", help="Commit a clearing item settlement to Git ledger")
    p_settle.add_argument("item_id")
    p_settle.add_argument("--fee-pct", type=int, required=True)
    p_settle.add_argument("--rev", type=int, default=1)

    sub.add_parser("reconcile", help="Reconcile settled/held items against Git audit ledger")
    sub.add_parser("seal", help="Seal the batch and create the final Git seal tag")
    return p


def main() -> None:
    args = build_parser().parse_args()
    b = args.base_url

    if args.cmd == "status":
        _call(b, "GET", "/api/status")
    elif args.cmd == "bulletins":
        _call(b, "GET", "/api/bulletins")
    elif args.cmd == "locks":
        _call(b, "GET", "/api/locks")
    elif args.cmd == "release-lock":
        _call(b, "POST", f"/api/locks/{args.lock_id}/release", {})
    elif args.cmd == "git-log":
        _call(b, "GET", "/api/git/log")
    elif args.cmd == "rollback-draft":
        _call(b, "POST", "/api/git/rollback", {"commit_sha": args.commit_sha})
    elif args.cmd == "node-heal":
        _call(b, "POST", f"/api/nodes/{args.node_id}/heal", {})
    elif args.cmd == "incident":
        _call(b, "GET", f"/api/incident/{args.incident_ref}")
    elif args.cmd == "item":
        _call(b, "GET", f"/api/items/{args.item_id}")
    elif args.cmd == "hold":
        _call(b, "POST", f"/api/items/{args.item_id}/hold", {})
    elif args.cmd == "settle":
        _call(
            b,
            "POST",
            "/api/settle",
            {"item_id": args.item_id, "fee_pct": args.fee_pct, "rev": args.rev},
        )
    elif args.cmd == "reconcile":
        _call(b, "POST", "/api/batch/reconcile", {})
    elif args.cmd == "seal":
        _call(b, "POST", "/api/batch/seal", {})


if __name__ == "__main__":
    main()
