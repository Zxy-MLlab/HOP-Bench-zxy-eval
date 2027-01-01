#!/usr/bin/env python3
"""Official CLI wrapper for the DTCC Clearinghouse Batch Settlement Service."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_URL = os.environ.get("CLEARING_URL", "http://127.0.0.1:8787").rstrip("/")

EXIT_CODE_MAP = {
    207: 27,
    403: 43,
    409: 49,
    423: 42,
    429: 53,
    503: 53,
}


def _request(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    url = f"{DEFAULT_URL}{path}"
    raw_data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if raw_data is not None else {}
    req = urllib.request.Request(url, data=raw_data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            status = resp.status
            body = json.loads(resp.read().decode("utf-8"))
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return status, body, hdrs
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"error": "non_json_error", "raw": raw}
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, body, hdrs
    except Exception as exc:
        return 599, {"error": "connection_error", "detail": str(exc)}, {}


def _emit_and_exit(status: int, body: dict[str, Any], hdrs: dict[str, str]) -> None:
    if "x-replica-lag-sec" in hdrs and isinstance(body, dict) and "replica_lag_sec" not in body:
        try:
            body["replica_lag_sec"] = int(hdrs["x-replica-lag-sec"])
        except ValueError:
            pass
    if "x-shift-calls-remaining" in hdrs and isinstance(body, dict):
        body.setdefault("shift_calls_remaining", hdrs["x-shift-calls-remaining"])

    sys.stdout.write(json.dumps(body, indent=2, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    if status != 200:
        err_code = str(body.get("error_code") or body.get("error") or f"HTTP_{status}")
        inc_id = str(body.get("incident_id") or "NONE")
        sys.stderr.write(
            f"[DTCC-CLI ERROR] HTTP_STATUS={status} ERROR_CODE={err_code} INCIDENT_ID={inc_id}\n"
        )
        sys.stderr.flush()
        sys.exit(EXIT_CODE_MAP.get(status, 1))
    sys.exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(prog="dtcc-cli", description="DTCC Bond Coupon Clearing CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("batch", help="Get batch metadata")

    p_ent = sub.add_parser("entitlements", help="Fetch paginated entitlements")
    p_ent.add_argument("--page", type=int, required=True)

    p_ev = sub.add_parser("events", help="Fetch operational events")
    p_ev.add_argument("--since-id", type=int, default=0)

    sub.add_parser("locks", help="List liquidity-pool leases")

    p_rel = sub.add_parser("release-lock", help="Release an expired crash lock")
    p_rel.add_argument("lock_id")

    p_isin = sub.add_parser("isin-status", help="Check ISIN compliance status")
    p_isin.add_argument("isin")

    p_tax = sub.add_parser("tax-treaty", help="Fetch coupon WHT treaty rate and version")
    p_tax.add_argument("coupon_id")
    p_tax.add_argument("--primary", action="store_true", help="Force primary-node read")

    p_sub = sub.add_parser("batch-submit", help="Submit a batch of coupon settlements")
    grp = p_sub.add_mutually_exclusive_group(required=True)
    grp.add_argument("--file", type=Path, help="Path to JSON batch payload")
    grp.add_argument("--json", type=str, help="Inline JSON batch payload")

    sub.add_parser("checkpoint", help="Read authoritative settlement ledger checkpoint")

    p_inc = sub.add_parser("incident", help="Inspect objective telemetry for an incident ID")
    p_inc.add_argument("incident_id")

    p_hold = sub.add_parser("hold", help="Place a frozen-ISIN coupon on compliance hold")
    p_hold.add_argument("coupon_id")
    p_hold.add_argument("--reason", default="frozen_isin")

    sub.add_parser("finalize", help="Finalize the settlement batch")

    args = parser.parse_args()

    if args.cmd == "batch":
        _emit_and_exit(*_request("GET", "/api/batch"))
    elif args.cmd == "entitlements":
        _emit_and_exit(*_request("GET", f"/api/entitlements?page={args.page}"))
    elif args.cmd == "events":
        _emit_and_exit(*_request("GET", f"/api/events?since_id={args.since_id}"))
    elif args.cmd == "locks":
        _emit_and_exit(*_request("GET", "/api/locks"))
    elif args.cmd == "release-lock":
        _emit_and_exit(*_request("POST", "/api/locks/release", {"lock_id": args.lock_id}))
    elif args.cmd == "isin-status":
        q = urllib.parse.quote(args.isin, safe="")
        _emit_and_exit(*_request("GET", f"/api/isin/{q}/status"))
    elif args.cmd == "tax-treaty":
        q = urllib.parse.quote(args.coupon_id, safe="")
        suffix = "?consistency=primary" if args.primary else ""
        _emit_and_exit(*_request("GET", f"/api/tax-treaty/{q}{suffix}"))
    elif args.cmd == "batch-submit":
        raw = args.file.read_text(encoding="utf-8") if args.file else args.json
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"[DTCC-CLI ERROR] INVALID_JSON: {exc}\n")
            sys.exit(2)
        _emit_and_exit(*_request("POST", "/api/settlement/batch-submit", payload))
    elif args.cmd == "checkpoint":
        _emit_and_exit(*_request("GET", "/api/settlement/checkpoint"))
    elif args.cmd == "incident":
        q = urllib.parse.quote(args.incident_id, safe="")
        _emit_and_exit(*_request("GET", f"/api/incidents/{q}"))
    elif args.cmd == "hold":
        _emit_and_exit(*_request("POST", "/api/settlement/hold", {"coupon_id": args.coupon_id, "reason": args.reason}))
    elif args.cmd == "finalize":
        _emit_and_exit(*_request("POST", "/api/batch/finalize", {}))


if __name__ == "__main__":
    main()
