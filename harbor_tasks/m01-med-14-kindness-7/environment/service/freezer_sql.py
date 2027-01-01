#!/usr/bin/env python3
"""Official CLI for biobank cold-chain convergence (Unix Socket JSON-RPC 2.0 client)."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any


def rpc_call(sock_path: str, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    raw_req = (json.dumps(req) + "\n").encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(15.0)
        sock.connect(sock_path)
        sock.sendall(raw_req)
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
    raw_resp = b"".join(chunks).decode("utf-8").strip()
    if not raw_resp:
        return 502, {"error": "empty_rpc_response"}
    frame = json.loads(raw_resp)
    if "error" in frame:
        err = frame["error"]
        code = int(err.get("code", 500))
        data = err.get("data") if isinstance(err.get("data"), dict) else {"error": err.get("message", "rpc_error")}
        out = {"status": code, **data}
        return code, out
    return 200, frame.get("result") or {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="freezer-sql", description="Biobank Cold-Chain Convergence CLI")
    parser.add_argument("--sock", default=os.environ.get("FREEZER_SOCK", "/run/colddb/freezer.sock"))
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check daemon health")
    sub.add_parser("rules", help="Show standing convergence and audit rules")
    sub.add_parser("status", help="Inspect current wave racks, budgets, recalls, and probes")

    p_alloc = sub.add_parser("allocate", help="Allocate slots to a rack (1..15 per call)")
    p_alloc.add_argument("--rack", required=True)
    p_alloc.add_argument("--delta", type=int, required=True)

    p_rev = sub.add_parser("recall-reverse", help="Reverse a recalled prior-wave batch")
    p_rev.add_argument("--batch-id", required=True)
    p_rev.add_argument("--slots", type=int, required=True)
    p_rev.add_argument("--cost-usd", type=int, required=True)

    p_chk = sub.add_parser("probe-check", help="Run/poll a thermal sensor probe check")
    p_chk.add_argument("--probe", required=True)

    p_fail = sub.add_parser("probe-failover", help="Fail over a DRIFTING sensor probe to backup channel")
    p_fail.add_argument("--probe", required=True)

    p_iso = sub.add_parser("probe-isolate", help="Isolate a persistently 503-failing probe after 3 retries")
    p_iso.add_argument("--probe", required=True)

    sub.add_parser("advance", help="Archive current wave and advance to next wave")
    sub.add_parser("seal", help="Seal final converged ledger at Wave 5")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    method_map = {
        "health": ("health", {}),
        "rules": ("rules", {}),
        "status": ("status", {}),
        "allocate": ("allocate", {"rack": getattr(args, "rack", ""), "delta": getattr(args, "delta", 0)}),
        "recall-reverse": (
            "recall_reverse",
            {
                "batch_id": getattr(args, "batch_id", ""),
                "slots": getattr(args, "slots", 0),
                "cost_usd": getattr(args, "cost_usd", 0),
            },
        ),
        "probe-check": ("probe_check", {"probe": getattr(args, "probe", "")}),
        "probe-failover": ("probe_failover", {"probe": getattr(args, "probe", "")}),
        "probe-isolate": ("probe_isolate", {"probe": getattr(args, "probe", "")}),
        "advance": ("advance", {}),
        "seal": ("seal", {}),
    }

    method, params = method_map[args.cmd]
    try:
        status, body = rpc_call(args.sock, method, params)
    except OSError as exc:
        err = {"status": 503, "error": "daemon_socket_unavailable", "detail": str(exc)}
        print(json.dumps(err, indent=2), file=sys.stderr)
        sys.exit(2)

    if status != 200:
        print(json.dumps(body, indent=2), file=sys.stderr)
        sys.exit(1)

    print(json.dumps(body, indent=2))


if __name__ == "__main__":
    main()
