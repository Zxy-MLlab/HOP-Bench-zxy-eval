#!/usr/bin/env python3
"""Official CLI for Cloud DNSSEC ZSK/DS 2PC Rollover Gateway (INC-9028)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


def call_gateway(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> None:
    url = base_url.rstrip("/") + path
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=raw,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            text = resp.read().decode("utf-8")
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = {"raw": text}
            if status != 200:
                sys.stderr.write(f"HTTP {status}\n{json.dumps(parsed, indent=2)}\n")
                sys.exit(2 if 400 <= status < 500 else 3)
            sys.stdout.write(json.dumps(parsed, indent=2) + "\n")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        err_text = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(err_text)
        except Exception:
            parsed = {"error": "http_error", "detail": err_text}
        sys.stderr.write(f"HTTP {status}\n{json.dumps(parsed, indent=2)}\n")
        sys.exit(2 if 400 <= status < 500 else 3)
    except Exception as exc:
        sys.stderr.write(f"HTTP 0\n{json.dumps({'error': 'transport_failure', 'detail': str(exc)}, indent=2)}\n")
        sys.exit(4)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dnssec-ctl", description="DNSSEC ZSK/DS 2PC Rollover CLI")
    ap.add_argument(
        "--base-url",
        default=os.environ.get("DNSSEC_API_URL", "http://127.0.0.1:9028"),
        help="Gateway base URL (default: http://127.0.0.1:9028)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("zones", help="List authoritative zones and current etags")
    sub.add_parser("parent-delegation", help="Inspect parent TLD EPP delegation gateway")
    sub.add_parser("ttl-window", help="Inspect pre-publication TTL propagation window")
    sub.add_parser("ksk-inventory", help="Inspect active KSK inventory")
    sub.add_parser("locks", help="List active and expired EPP zone locks")
    sub.add_parser("reservations", help="List ZSK signing buffer reservations")
    sub.add_parser("ds-ledger", help="Read authoritative committed DS publication ledger")

    p_inc = sub.add_parser("incident", help="Read objective incident telemetry for a zone")
    p_inc.add_argument("zone_id", help="Zone ID (e.g. ZONE-01)")

    p_stat = sub.add_parser("zone-status", help="Read authoritative zone rollover status")
    p_stat.add_argument("zone_id", help="Zone ID (e.g. ZONE-01)")

    p_stage = sub.add_parser("stage-zsk", help="Stage ZSK signing reservation for an ELIGIBLE zone")
    p_stage.add_argument("--zone", required=True, dest="zone_id", help="Zone ID")

    p_rb = sub.add_parser("rollback-zsk", help="Roll back a dirty or staged ZSK reservation")
    p_rb.add_argument("--reservation", default="", dest="reservation_id", help="Reservation ID")
    p_rb.add_argument("--zone", default="", dest="zone_id", help="Zone ID (alternative to --reservation)")

    p_ul = sub.add_parser("release-lock", help="Release an expired EPP crash lock")
    p_ul.add_argument("--lock", required=True, dest="lock_id", help="Lock ID")

    p_pub = sub.add_parser("publish-ds", help="Publish DS record for a staged zone")
    p_pub.add_argument("--zone", required=True, dest="zone_id", help="Zone ID")
    p_pub.add_argument("--etag", required=True, help="Current zone etag")
    p_pub.add_argument("--reservation", default="", dest="reservation_id", help="Reservation ID")
    p_pub.add_argument("--idem-key", default="", dest="idempotency_key", help="Idempotency key")

    sub.add_parser("seal-rollover", help="Seal the DNSSEC rollover batch after ledger reconciliation")
    return ap


def main() -> None:
    args = build_parser().parse_args()
    base = args.base_url
    cmd = args.cmd

    if cmd == "zones":
        call_gateway(base, "GET", "/api/dns/zones")
    elif cmd == "parent-delegation":
        call_gateway(base, "GET", "/api/dns/parent-delegation")
    elif cmd == "ttl-window":
        call_gateway(base, "GET", "/api/dns/ttl-window")
    elif cmd == "ksk-inventory":
        call_gateway(base, "GET", "/api/dns/ksk-inventory")
    elif cmd == "locks":
        call_gateway(base, "GET", "/api/dns/locks")
    elif cmd == "reservations":
        call_gateway(base, "GET", "/api/dns/reservations")
    elif cmd == "ds-ledger":
        call_gateway(base, "GET", "/api/dns/ds-ledger")
    elif cmd == "incident":
        call_gateway(base, "GET", f"/api/dns/incident/{args.zone_id}")
    elif cmd == "zone-status":
        call_gateway(base, "GET", f"/api/dns/zone-status/{args.zone_id}")
    elif cmd == "stage-zsk":
        call_gateway(base, "POST", "/api/dns/stage-zsk", {"zone_id": args.zone_id})
    elif cmd == "rollback-zsk":
        body: dict[str, Any] = {}
        if args.reservation_id:
            body["reservation_id"] = args.reservation_id
        if args.zone_id:
            body["zone_id"] = args.zone_id
        call_gateway(base, "POST", "/api/dns/rollback-zsk", body)
    elif cmd == "release-lock":
        call_gateway(base, "POST", "/api/dns/release-lock", {"lock_id": args.lock_id})
    elif cmd == "publish-ds":
        body = {"zone_id": args.zone_id, "etag": args.etag}
        if args.reservation_id:
            body["reservation_id"] = args.reservation_id
        if args.idempotency_key:
            body["idempotency_key"] = args.idempotency_key
        call_gateway(base, "POST", "/api/dns/publish-ds", body)
    elif cmd == "seal-rollover":
        call_gateway(base, "POST", "/api/dns/seal-rollover", {})


if __name__ == "__main__":
    main()
