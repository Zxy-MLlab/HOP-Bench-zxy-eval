#!/usr/bin/env python3
"""Official CLI for the 2024 Treasury Curve Archival Service (curve-cli)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = "http://127.0.0.1:9115"


def _base_url() -> str:
    return os.environ.get("CURVE_URL", DEFAULT_URL).rstrip("/")


def _call_api(method: str, path: str, payload: dict[str, Any] | None = None) -> int:
    url = _base_url() + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = int(resp.status)
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if status != 200:
                sys.stderr.write(f"HTTP {status} {raw}\n")
                return 1
            if raw:
                print(raw)
            return 0
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(body) if body else {"error": exc.reason}
            formatted = json.dumps(parsed, sort_keys=True, ensure_ascii=False)
        except json.JSONDecodeError:
            formatted = json.dumps({"error": body or str(exc.reason)}, ensure_ascii=False)
        sys.stderr.write(f"HTTP {exc.code} {formatted}\n")
        return 1
    except urllib.error.URLError as exc:
        err_json = json.dumps({"error": "connection_failed", "detail": str(exc.reason)}, ensure_ascii=False)
        sys.stderr.write(f"HTTP 0 {err_json}\n")
        return 2


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="curve-cli", description="2024 US Treasury Yield Curve Archival CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check service health")
    sub.add_parser("list", help="List live batch statuses and versions")

    p_fetch = sub.add_parser("fetch", help="Fetch authoritative daily observations for a batch")
    p_fetch.add_argument("batch_id", help="Batch ID (B01..B12)")

    p_status = sub.add_parser("status", help="Inspect authoritative stages, ledger, and locks for a batch")
    p_status.add_argument("batch_id", help="Batch ID (B01..B12)")

    p_stage = sub.add_parser("stage", help="Stage computed monthly summary for two-phase commit")
    p_stage.add_argument("batch_id", help="Batch ID (B01..B12)")
    p_stage.add_argument("--count", type=int, required=True)
    p_stage.add_argument("--inverted", type=int, required=True)
    p_stage.add_argument("--min-spread", type=int, required=True)
    p_stage.add_argument("--first-min", required=True)
    p_stage.add_argument("--epoch", type=int, required=True)
    p_stage.add_argument("--etag", required=True)
    p_stage.add_argument("--idem-key", required=True)

    p_rb = sub.add_parser("rollback", help="Roll back a dirty or uncommitted staging slot")
    p_rb.add_argument("batch_id", help="Batch ID (B01..B12)")
    p_rb.add_argument("--stage-id", required=True)

    p_cm = sub.add_parser("commit", help="Commit a staged monthly summary to the durable ledger")
    p_cm.add_argument("batch_id", help="Batch ID (B01..B12)")
    p_cm.add_argument("--stage-id", required=True)
    p_cm.add_argument("--idem-key", required=True)

    p_inc = sub.add_parser("incident", help="Inspect raw objective telemetry for an incident ID")
    p_inc.add_argument("incident_id", help="Incident ID (e.g. INC-B02-0001)")

    sub.add_parser("locks", help="List all batch locks (expired crash locks and active leases)")

    p_ul = sub.add_parser("unlock", help="Release an expired crash lock")
    p_ul.add_argument("lock_id", help="Lock ID")

    sub.add_parser("ledger", help="Read all committed ledger entries")
    sub.add_parser("reconcile", help="Run global ledger reconciliation prior to sealing")
    sub.add_parser("seal", help="Seal the 2024 Treasury Curve archive after reconciliation")

    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "health":
        return _call_api("GET", "/health")
    if args.cmd == "list":
        return _call_api("GET", "/api/v1/batches")
    if args.cmd == "fetch":
        return _call_api("GET", f"/api/v1/batches/{args.batch_id}")
    if args.cmd == "status":
        return _call_api("GET", f"/api/v1/batches/{args.batch_id}/status")
    if args.cmd == "stage":
        return _call_api(
            "POST",
            f"/api/v1/batches/{args.batch_id}/stage",
            {
                "count": args.count,
                "inverted_days": args.inverted,
                "min_spread_bps": args.min_spread,
                "first_min_date": args.first_min,
                "epoch": args.epoch,
                "etag": args.etag,
                "idem_key": args.idem_key,
            },
        )
    if args.cmd == "rollback":
        return _call_api("POST", f"/api/v1/batches/{args.batch_id}/rollback", {"stage_id": args.stage_id})
    if args.cmd == "commit":
        return _call_api(
            "POST",
            f"/api/v1/batches/{args.batch_id}/commit",
            {"stage_id": args.stage_id, "idem_key": args.idem_key},
        )
    if args.cmd == "incident":
        return _call_api("GET", f"/api/v1/incidents/{args.incident_id}")
    if args.cmd == "locks":
        return _call_api("GET", "/api/v1/locks")
    if args.cmd == "unlock":
        return _call_api("POST", f"/api/v1/locks/{args.lock_id}/release", {})
    if args.cmd == "ledger":
        return _call_api("GET", "/api/v1/ledger")
    if args.cmd == "reconcile":
        return _call_api("GET", "/api/v1/reconcile")
    if args.cmd == "seal":
        return _call_api("POST", "/api/v1/seal", {})
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
