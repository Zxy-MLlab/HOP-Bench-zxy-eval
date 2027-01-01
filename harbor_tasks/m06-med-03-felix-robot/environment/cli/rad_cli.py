#!/usr/bin/env python3
"""Official Radiology PACS/RIS 2PC CLI wrapper (rad-cli) for m06-med-03-felix-robot."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

STATUS_EXIT_CODES = {
    400: 40,
    404: 44,
    409: 49,
    423: 23,
    503: 53,
    504: 54,
}


def _call(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> None:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            sys.stdout.write(json.dumps(parsed, indent=2) + "\n")
            sys.exit(0)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(raw)
        except Exception:
            err_obj = {"error": raw.strip() or f"http_{exc.code}"}
        code = err_obj.get("error", "http_error")
        oid = err_obj.get("order_id", "")
        inc = err_obj.get("incident_id", "")
        lk = err_obj.get("lock_id", "")
        parts = [f"http_status={exc.code}", f"error={code}"]
        if oid:
            parts.append(f"order_id={oid}")
        if lk:
            parts.append(f"lock_id={lk}")
        if inc:
            parts.append(f"incident_id={inc}")
        sys.stderr.write(f"[RAD-CLI ERROR] {' | '.join(parts)}\n")
        sys.stderr.write(json.dumps(err_obj) + "\n")
        sys.exit(STATUS_EXIT_CODES.get(exc.code, 1))
    except Exception as exc:
        sys.stderr.write(f"[RAD-CLI ERROR] transport_error={exc}\n")
        sys.exit(2)


def main() -> None:
    ap = argparse.ArgumentParser(prog="rad-cli", description="Radiology PACS/RIS Contrast 2PC CLI")
    ap.add_argument(
        "--base-url",
        default=os.environ.get("RAD_BASE_URL", "http://127.0.0.1:9022"),
        help="RIS/PACS gateway base URL",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("orders", help="List live morning imaging orders")
    sub.add_parser("vault", help="Inspect contrast vault stock and audit mode")
    sub.add_parser("locks", help="List active and expired scanner-bay locks")

    p_reclaim = sub.add_parser("lock-reclaim", help="Reclaim an expired crash lock")
    p_reclaim.add_argument("lock_id", help="Lock ID to reclaim")

    p_alloc = sub.add_parser("allocate", help="Phase 1: allocate contrast syringe for an order")
    p_alloc.add_argument("order_id", help="Imaging order ID")

    p_disp = sub.add_parser("dispatch", help="Phase 2: dispatch contrast syringe to scanner bay")
    p_disp.add_argument("order_id", help="Imaging order ID")
    p_disp.add_argument("--version", type=int, default=None, help="Live order protocol version")

    sub.add_parser("dispatched", help="Read committed dispatched contrast ledger")

    p_inc = sub.add_parser("incident", help="Query objective telemetry for an incident ID")
    p_inc.add_argument("incident_id", help="Incident ID returned by a failed operation")

    sub.add_parser("close-queue", help="Finalize and seal the morning radiology queue")

    args = ap.parse_args()
    base = args.base_url

    if args.cmd == "orders":
        _call(base, "GET", "/api/rad/orders")
    elif args.cmd == "vault":
        _call(base, "GET", "/api/rad/vault")
    elif args.cmd == "locks":
        _call(base, "GET", "/api/rad/locks")
    elif args.cmd == "lock-reclaim":
        _call(base, "POST", "/api/rad/locks/reclaim", {"lock_id": args.lock_id})
    elif args.cmd == "allocate":
        _call(base, "POST", "/api/rad/allocate", {"order_id": args.order_id})
    elif args.cmd == "dispatch":
        payload: dict[str, Any] = {"order_id": args.order_id}
        if args.version is not None:
            payload["version"] = args.version
        _call(base, "POST", "/api/rad/dispatch", payload)
    elif args.cmd == "dispatched":
        _call(base, "GET", "/api/rad/dispatched")
    elif args.cmd == "incident":
        _call(base, "GET", f"/api/rad/incident/{args.incident_id}")
    elif args.cmd == "close-queue":
        _call(base, "POST", "/api/rad/close-queue", {})


if __name__ == "__main__":
    main()
