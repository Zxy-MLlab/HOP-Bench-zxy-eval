#!/usr/bin/env python3
"""Official CLI client for Corporate Payroll ACH 2PC Service (m06-fin-02-felix)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("ACH_2PC_URL", "http://127.0.0.1:9016").rstrip("/")


def _call(method: str, path: str, body: dict | None = None) -> tuple[int, dict, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            rem = resp.headers.get("X-Shift-Calls-Remaining", "")
            return resp.status, json.loads(raw) if raw else {}, rem
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        rem = exc.headers.get("X-Shift-Calls-Remaining", "") if exc.headers else ""
        try:
            payload = json.loads(raw) if raw else {"error": str(exc)}
        except Exception:
            payload = {"error": raw or str(exc)}
        return exc.code, payload, rem
    except Exception as exc:
        return 599, {"error": "connection_error", "detail": str(exc)}, ""


def main() -> int:
    ap = argparse.ArgumentParser(prog="ach-cli", description="Corporate Payroll ACH 2PC CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("roster", help="Fetch live payroll batch roster")
    sub.add_parser("funding", help="Fetch corporate treasury funding snapshot")
    sub.add_parser("bulletins", help="Fetch live post-handover treasury bulletins")
    sub.add_parser("locks", help="List active and expired session locks")

    p_unlock = sub.add_parser("unlock", help="Release an expired crashed-session lock")
    p_unlock.add_argument("lock_id")

    p_item = sub.add_parser("item", help="Fetch latest single payroll item")
    p_item.add_argument("item_id")

    p_status = sub.add_parser("status", help="Query authoritative 2PC status for an item")
    p_status.add_argument("item_id")

    p_inc = sub.add_parser("incident", help="Fetch raw incident telemetry for an item")
    p_inc.add_argument("item_id")

    p_prep = sub.add_parser("prepare", help="Phase 1: reserve treasury funds for an item")
    p_prep.add_argument("item_id")
    p_prep.add_argument("--version", type=int, required=True)
    p_prep.add_argument("--etag", required=True)
    p_prep.add_argument("--net-cents", type=int, required=True)

    p_abort = sub.add_parser("abort-reservation", help="Release an orphan or stuck reservation")
    p_abort.add_argument("reservation_id")

    p_comm = sub.add_parser("commit", help="Phase 2: commit disbursement for an item")
    p_comm.add_argument("item_id")
    p_comm.add_argument("--reservation", required=True)
    p_comm.add_argument("--version", type=int, required=True)
    p_comm.add_argument("--etag", required=True)
    p_comm.add_argument("--net-cents", type=int, required=True)
    p_comm.add_argument("--idempotency-key", required=True)

    sub.add_parser("ledger", help="Fetch global committed ACH disbursement ledger")
    sub.add_parser("close", help="Seal ACH payroll batch")

    args = ap.parse_args()

    if args.cmd == "roster":
        st, payload, rem = _call("GET", "/api/ach/roster")
    elif args.cmd == "funding":
        st, payload, rem = _call("GET", "/api/ach/funding")
    elif args.cmd == "bulletins":
        st, payload, rem = _call("GET", "/api/ach/bulletins")
    elif args.cmd == "locks":
        st, payload, rem = _call("GET", "/api/ach/locks")
    elif args.cmd == "unlock":
        st, payload, rem = _call("POST", f"/api/ach/locks/{urllib.parse.quote(args.lock_id)}/unlock", {})
    elif args.cmd == "item":
        st, payload, rem = _call("GET", f"/api/ach/item/{urllib.parse.quote(args.item_id)}")
    elif args.cmd == "status":
        st, payload, rem = _call("GET", f"/api/ach/status?item_id={urllib.parse.quote(args.item_id)}")
    elif args.cmd == "incident":
        st, payload, rem = _call("GET", f"/api/ach/incident/{urllib.parse.quote(args.item_id)}")
    elif args.cmd == "prepare":
        st, payload, rem = _call(
            "POST",
            "/api/ach/prepare",
            {
                "item_id": args.item_id,
                "version": args.version,
                "etag": args.etag,
                "expected_net_cents": args.net_cents,
            },
        )
    elif args.cmd == "abort-reservation":
        st, payload, rem = _call(
            "POST",
            f"/api/ach/reservations/{urllib.parse.quote(args.reservation_id)}/abort",
            {},
        )
    elif args.cmd == "commit":
        st, payload, rem = _call(
            "POST",
            "/api/ach/commit",
            {
                "item_id": args.item_id,
                "reservation_id": args.reservation,
                "version": args.version,
                "etag": args.etag,
                "expected_net_cents": args.net_cents,
                "idempotency_key": args.idempotency_key,
            },
        )
    elif args.cmd == "ledger":
        st, payload, rem = _call("GET", "/api/ach/ledger")
    elif args.cmd == "close":
        st, payload, rem = _call("POST", "/api/ach/close", {})
    else:
        print(f"[ACH-CLI ERROR] unknown command: {args.cmd}", file=sys.stderr)
        return 2

    if rem:
        payload_out = {**payload, "_shift_calls_remaining": int(rem)} if isinstance(payload, dict) else payload
    else:
        payload_out = payload

    if st == 200:
        print(json.dumps(payload_out, indent=2))
        return 0

    code = payload.get("code", payload.get("error", "HTTP_ERROR")) if isinstance(payload, dict) else "HTTP_ERROR"
    print(f"[ACH-CLI FAULT] HTTP {st} {code}: {json.dumps(payload_out)}", file=sys.stderr)
    return 22 if st == 202 else max(1, min(125, st % 100 or 1))


if __name__ == "__main__":
    raise SystemExit(main())
