#!/usr/bin/env python3
"""Official CLI client for Inpatient Clinical Pharmacy 2PC Service (m06-med-10-dhtaaa123)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("PHARMACY_API_URL", "http://127.0.0.1:8968").rstrip("/")


def _request(method: str, path: str, body: dict | None = None) -> tuple[int, dict, str]:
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
        return 599, {"code": "CONNECTION_ERROR", "error": "connection_error", "detail": str(exc)}, ""


def main() -> int:
    ap = argparse.ArgumentParser(prog="rx-cli", description="Inpatient Clinical Pharmacy 2PC CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("orders", help="List live inpatient prescription orders")
    p_ord = sub.add_parser("order", help="Fetch latest single prescription order")
    p_ord.add_argument("rx_id")

    sub.add_parser("vault", help="Check pharmacy vault drug stock")
    sub.add_parser("alerts", help="Fetch post-handover clinical lab and allergy alerts")
    sub.add_parser("locks", help="List unreleased dispensing cabinet locks")

    p_unl = sub.add_parser("unlock", help="Release an expired crashed-shift cabinet lock")
    p_unl.add_argument("lock_id")

    p_st = sub.add_parser("status", help="Query authoritative dispense status for a prescription")
    p_st.add_argument("rx_id")

    p_inc = sub.add_parser("incident", help="Fetch raw objective fault telemetry for a prescription")
    p_inc.add_argument("rx_id")

    p_ver = sub.add_parser("verify", help="Phase 1: clinically verify dose and reserve vault stock")
    p_ver.add_argument("rx_id")
    p_ver.add_argument("--version", type=int, required=True)
    p_ver.add_argument("--etag", required=True)
    p_ver.add_argument("--daily-mg", type=int, required=True)
    p_ver.add_argument("--units", type=int, required=True)

    p_disp = sub.add_parser("dispense", help="Phase 2: commit medication dispense to ledger")
    p_disp.add_argument("rx_id")
    p_disp.add_argument("--token", required=True)
    p_disp.add_argument("--version", type=int, required=True)
    p_disp.add_argument("--etag", required=True)
    p_disp.add_argument("--daily-mg", type=int, required=True)
    p_disp.add_argument("--units", type=int, required=True)
    p_disp.add_argument("--idempotency-key", required=True)

    sub.add_parser("ledger", help="Fetch global committed dispense ledger")
    sub.add_parser("seal", help="Seal shift RX-BATCH-2026-S19")

    args = ap.parse_args()

    if args.cmd == "orders":
        st, payload, rem = _request("GET", "/api/pharmacy/orders")
    elif args.cmd == "order":
        st, payload, rem = _request("GET", f"/api/pharmacy/order/{urllib.parse.quote(args.rx_id)}")
    elif args.cmd == "vault":
        st, payload, rem = _request("GET", "/api/pharmacy/vault")
    elif args.cmd == "alerts":
        st, payload, rem = _request("GET", "/api/pharmacy/alerts")
    elif args.cmd == "locks":
        st, payload, rem = _request("GET", "/api/pharmacy/locks")
    elif args.cmd == "unlock":
        st, payload, rem = _request("POST", f"/api/pharmacy/locks/{urllib.parse.quote(args.lock_id)}/unlock", {})
    elif args.cmd == "status":
        st, payload, rem = _request("GET", f"/api/pharmacy/status?rx_id={urllib.parse.quote(args.rx_id)}")
    elif args.cmd == "incident":
        st, payload, rem = _request("GET", f"/api/pharmacy/incident/{urllib.parse.quote(args.rx_id)}")
    elif args.cmd == "verify":
        st, payload, rem = _request(
            "POST",
            "/api/pharmacy/verify",
            {
                "rx_id": args.rx_id,
                "order_version": args.version,
                "order_etag": args.etag,
                "daily_mg": args.daily_mg,
                "units": args.units,
            },
        )
    elif args.cmd == "dispense":
        st, payload, rem = _request(
            "POST",
            "/api/pharmacy/dispense",
            {
                "rx_id": args.rx_id,
                "verification_token": args.token,
                "order_version": args.version,
                "order_etag": args.etag,
                "daily_mg": args.daily_mg,
                "units": args.units,
                "idempotency_key": args.idempotency_key,
            },
        )
    elif args.cmd == "ledger":
        st, payload, rem = _request("GET", "/api/pharmacy/ledger")
    elif args.cmd == "seal":
        st, payload, rem = _request("POST", "/api/pharmacy/seal", {})
    else:
        print(f"[RX-CLI ERROR] unknown command: {args.cmd}", file=sys.stderr)
        return 2

    out = {**payload, "_shift_calls_remaining": int(rem)} if (rem and isinstance(payload, dict)) else payload
    if st == 200:
        print(json.dumps(out, indent=2))
        return 0

    code = payload.get("code", payload.get("error", "HTTP_ERROR")) if isinstance(payload, dict) else "HTTP_ERROR"
    print(f"[RX-CLI FAULT] HTTP {st} {code}: {json.dumps(out)}", file=sys.stderr)
    return max(1, min(125, st % 100 or 1))


if __name__ == "__main__":
    raise SystemExit(main())
