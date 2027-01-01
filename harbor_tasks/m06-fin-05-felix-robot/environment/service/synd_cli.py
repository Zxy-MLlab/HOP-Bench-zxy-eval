#!/usr/bin/env python3
"""Official CLI for Syndicated Loan Drawdown & Multi-Lender Escrow Gateway (SYND-ESC-2026Q4-05)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import sys
from typing import Any

DEFAULT_SOCK = "/run/synd-escrow/gateway.sock"


def _send_ipc(method: str, path: str, headers: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    sock_path = os.environ.get("SYND_ESCROW_SOCK", DEFAULT_SOCK)
    frame = json.dumps(
        {
            "method": method,
            "path": path,
            "headers": headers or {},
            "body": body or {},
        },
        ensure_ascii=False,
    ).encode("utf-8") + b"\n"

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(20.0)
        conn.connect(sock_path)
        conn.sendall(frame)
        chunks: list[bytes] = []
        while True:
            data = conn.recv(65536)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        raise RuntimeError("Empty response from escrow IPC daemon.")
    parsed = json.loads(raw)
    return int(parsed.get("status", 500)), parsed.get("body") or {}


def _emit_and_exit(status: int, body: dict[str, Any]) -> int:
    rendered = json.dumps(body, indent=2, ensure_ascii=False)
    if status == 200:
        print(rendered)
        return 0
    print(f"HTTP {status}", file=sys.stderr)
    print(rendered, file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="synd-cli", description="Syndicated Loan Escrow Gateway CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check escrow gateway readiness")
    sub.add_parser("roster", help="Fetch all tranches in facility window")
    sub.add_parser("locks", help="List active and expired facility leases")
    sub.add_parser("reconcile", help="Run authoritative ledger reconciliation before closeout")

    p_tr = sub.add_parser("tranche", help="Fetch authoritative single-tranche terms, version, and ETag")
    p_tr.add_argument("tranche_id")

    p_inc = sub.add_parser("incident", help="Fetch objective telemetry for the latest fault on a tranche")
    p_inc.add_argument("tranche_id")

    p_ul = sub.add_parser("unlock", help="Release an expired facility lease on a tranche")
    p_ul.add_argument("tranche_id")
    p_ul.add_argument("--lock-id", required=True, dest="lock_id")

    p_cm = sub.add_parser("commit", help="Commit a covenant-compliant tranche with If-Match ETag and settlement slices")
    p_cm.add_argument("tranche_id")
    p_cm.add_argument("--if-match", required=True, dest="if_match")
    p_cm.add_argument("--net-usd", required=True, type=float, dest="net_usd")
    p_cm.add_argument("--bank-a", required=True, type=float, dest="bank_a")
    p_cm.add_argument("--bank-b", required=True, type=float, dest="bank_b")
    p_cm.add_argument("--bank-c", required=True, type=float, dest="bank_c")

    p_sp = sub.add_parser("suspend", help="Suspend an ineligible or covenant-breaching tranche with If-Match ETag")
    p_sp.add_argument("tranche_id")
    p_sp.add_argument("--if-match", required=True, dest="if_match")
    p_sp.add_argument("--reason", required=True)

    p_cl = sub.add_parser("closeout", help="Submit final reconciled facility closeout JSON")
    p_cl.add_argument("--file", required=True, type=Path, dest="file_path")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.cmd == "health":
            st, body = _send_ipc("GET", "/health")
        elif args.cmd == "roster":
            st, body = _send_ipc("GET", "/roster")
        elif args.cmd == "locks":
            st, body = _send_ipc("GET", "/locks")
        elif args.cmd == "reconcile":
            st, body = _send_ipc("POST", "/reconcile")
        elif args.cmd == "tranche":
            st, body = _send_ipc("GET", f"/tranche/{args.tranche_id}")
        elif args.cmd == "incident":
            st, body = _send_ipc("GET", f"/incident/{args.tranche_id}")
        elif args.cmd == "unlock":
            st, body = _send_ipc("POST", f"/locks/{args.tranche_id}/release", body={"lock_id": args.lock_id})
        elif args.cmd == "commit":
            st, body = _send_ipc(
                "POST",
                f"/tranche/{args.tranche_id}/commit",
                headers={"If-Match": args.if_match},
                body={
                    "net_disbursement_usd": args.net_usd,
                    "bank_a_usd": args.bank_a,
                    "bank_b_usd": args.bank_b,
                    "bank_c_usd": args.bank_c,
                },
            )
        elif args.cmd == "suspend":
            st, body = _send_ipc(
                "POST",
                f"/tranche/{args.tranche_id}/suspend",
                headers={"If-Match": args.if_match},
                body={"reason": args.reason},
            )
        elif args.cmd == "closeout":
            payload = json.loads(args.file_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Closeout file must contain a JSON object.")
            st, body = _send_ipc("POST", "/closeout", body=payload)
        else:
            raise ValueError(f"Unsupported command: {args.cmd}")
        return _emit_and_exit(st, body)
    except (OSError, ValueError, RuntimeError) as exc:
        print("HTTP 503", file=sys.stderr)
        print(json.dumps({"error": str(exc), "code": "CLI_TRANSPORT_ERROR"}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
