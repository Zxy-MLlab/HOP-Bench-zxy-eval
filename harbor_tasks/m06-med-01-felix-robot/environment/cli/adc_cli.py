#!/usr/bin/env python3
"""Official CLI for Inpatient ADC Controlled-Substance Unix-Socket IPC Service."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any

DEFAULT_SOCKET = "/run/adc-ipc/adc.sock"


def send_ipc(op: str, params: dict[str, Any] | None = None, headers: dict[str, Any] | None = None) -> dict[str, Any]:
    sock_path = os.environ.get("ADC_SOCKET_PATH", DEFAULT_SOCKET)
    payload = json.dumps({"op": op, "params": params or {}, "headers": headers or {}}, sort_keys=True) + "\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(15.0)
            client.connect(sock_path)
            client.sendall(payload.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = client.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8").strip()
            return json.loads(raw)
    except Exception as exc:
        err = {"error": "ipc_connection_error", "socket": sock_path, "detail": str(exc)}
        sys.stderr.write(f"HTTP 503\n{json.dumps(err, indent=2, sort_keys=True)}\n")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="adc-cli", description="Inpatient ADC Controlled-Substance CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check ADC daemon liveness")
    sub.add_parser("shift", help="Inspect shift metadata")
    sub.add_parser("roster", help="Fetch live shift order roster with current versions and ETags")

    p_order = sub.add_parser("order", help="Fetch live record for a single order")
    p_order.add_argument("order_id")

    p_locks = sub.add_parser("locks", help="List cabinet drawer locks")
    p_locks.add_argument("--state", default="", help="Optional state filter")

    p_unlock = sub.add_parser("unlock", help="Release a cabinet drawer lock")
    p_unlock.add_argument("--lock-id", required=True)

    p_hold = sub.add_parser("hold", help="Place a contraindicated order on pharmacy hold")
    p_hold.add_argument("--order-id", required=True)
    p_hold.add_argument("--if-match", default="", help="Current ETag of the order")
    p_hold.add_argument("--reason", default="allergy_contraindication")

    p_disp = sub.add_parser("dispense", help="Commit a controlled-substance dispense with optimistic lock ETag")
    p_disp.add_argument("--order-id", required=True)
    p_disp.add_argument("--dose-mg", type=float, required=True)
    p_disp.add_argument("--if-match", default="", help="Authoritative If-Match ETag")
    p_disp.add_argument("--idempotency-key", required=True)
    p_disp.add_argument("--force-override", action="store_true", help="Legacy emergency override (bypasses ETag check)")

    p_status = sub.add_parser("status", help="Read authoritative dispense ledger status for an order")
    p_status.add_argument("order_id")

    p_inc = sub.add_parser("incident", help="Fetch objective telemetry for a recorded fault incident")
    p_inc.add_argument("incident_id")

    sub.add_parser("ledger", help="Fetch and reconcile the full shift dispensing ledger")
    sub.add_parser("close", help="Close shift and obtain authoritative shift seal")

    args = parser.parse_args()
    params: dict[str, Any] = {}
    headers: dict[str, Any] = {}

    if args.cmd == "order":
        params["order_id"] = args.order_id
    elif args.cmd == "locks":
        if args.state:
            params["state"] = args.state
    elif args.cmd == "unlock":
        params["lock_id"] = args.lock_id
    elif args.cmd == "hold":
        params["order_id"] = args.order_id
        params["reason"] = args.reason
        if args.if_match:
            headers["If-Match"] = args.if_match
    elif args.cmd == "dispense":
        params["order_id"] = args.order_id
        params["dose_mg"] = args.dose_mg
        params["idempotency_key"] = args.idempotency_key
        params["force_override"] = bool(args.force_override)
        if args.if_match:
            headers["If-Match"] = args.if_match
    elif args.cmd == "status":
        params["order_id"] = args.order_id
    elif args.cmd == "incident":
        params["incident_id"] = args.incident_id

    resp = send_ipc(args.cmd, params, headers)
    status = int(resp.get("status", 500))
    body = resp.get("body", {})
    resp_headers = resp.get("headers", {})

    if status != 200:
        err_out = {"status": status, "headers": resp_headers, "error_body": body}
        sys.stderr.write(f"HTTP {status}\n{json.dumps(err_out, indent=2, sort_keys=True)}\n")
        sys.exit(1)

    sys.stdout.write(json.dumps(body, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
