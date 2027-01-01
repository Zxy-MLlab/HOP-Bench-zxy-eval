#!/usr/bin/env python3
"""Official CLI for Audit Archive Allocation Recovery over Unix Domain Socket IPC."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any

DEFAULT_SOCKET = "/run/archive-vault/vault.sock"


def ipc_call(op: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    sock_path = os.environ.get("ARCHIVE_SOCKET", DEFAULT_SOCKET)
    req = {"op": op, "params": params or {}, "headers": headers or {}}
    wire = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(15.0)
        try:
            sock.connect(sock_path)
        except OSError as exc:
            err = {"error": "ipc_socket_unavailable", "socket": sock_path, "detail": str(exc)}
            sys.stderr.write(f"HTTP 503\n{json.dumps(err, indent=2, sort_keys=True)}\n")
            sys.exit(1)
        sock.sendall(wire)
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break

    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        err = {"error": "empty_ipc_response"}
        sys.stderr.write(f"HTTP 502\n{json.dumps(err, indent=2, sort_keys=True)}\n")
        sys.exit(1)

    env = json.loads(raw)
    return int(env.get("status", 500)), env.get("body", {}), env.get("headers", {})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="archive-cli", description="Audit Archive Allocation Vault CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Check vault IPC daemon liveness")
    sub.add_parser("handover", help="Inspect handover metadata and batch list")
    sub.add_parser("balance", help="Inspect cross-batch ledger totals")

    p_app = sub.add_parser("approvals", help="Read approved shard MiB quotas for a batch")
    p_app.add_argument("batch")
    p_app.add_argument("--consistency", default="default", choices=["default", "primary"])

    p_jrn = sub.add_parser("journal", help="Read durable shard journal, version, and ETag for a batch")
    p_jrn.add_argument("batch")

    p_hf = sub.add_parser("handoff", help="Read peer standby handoff stream for a batch")
    p_hf.add_argument("batch")
    p_hf.add_argument("--cursor", type=int, default=0)

    p_lk = sub.add_parser("locks", help="Inspect active and expired batch lease locks")
    p_lk.add_argument("--batch", default=None)

    p_rel = sub.add_parser("release-lock", help="Release a batch lease lock by lock_id")
    p_rel.add_argument("lock_id")

    p_inc = sub.add_parser("incident", help="Inspect objective fault telemetry for a batch")
    p_inc.add_argument("batch")

    p_post = sub.add_parser("post", help="Post new shard allocations to a batch journal")
    p_post.add_argument("batch")
    p_post.add_argument("--allocations", required=True, help='JSON object, e.g. \'{"SH-103": 240}\'')
    p_post.add_argument("--if-match", default="", help="Optimistic concurrency ETag from journal")

    p_am = sub.add_parser("amend", help="Amend a committed shard MiB value using CAS + ETag")
    p_am.add_argument("batch")
    p_am.add_argument("--shard", required=True)
    p_am.add_argument("--expected-mib", type=int, required=True)
    p_am.add_argument("--target-mib", type=int, required=True)
    p_am.add_argument("--if-match", default="", help="Optimistic concurrency ETag from journal")

    p_cf = sub.add_parser("confirm", help="Confirm and seal a reconciled batch")
    p_cf.add_argument("batch")
    p_cf.add_argument("--if-match", default="", help="Optimistic concurrency ETag from journal")

    return p


def main() -> None:
    args = build_parser().parse_args()
    hdrs: dict[str, str] = {}

    if args.cmd == "health":
        st, body, _ = ipc_call("health")
    elif args.cmd == "handover":
        st, body, _ = ipc_call("handover")
    elif args.cmd == "balance":
        st, body, _ = ipc_call("balance")
    elif args.cmd == "approvals":
        st, body, _ = ipc_call("approvals", {"batch": args.batch, "consistency": args.consistency})
    elif args.cmd == "journal":
        st, body, _ = ipc_call("journal", {"batch": args.batch})
    elif args.cmd == "handoff":
        st, body, _ = ipc_call("handoff", {"batch": args.batch, "cursor": args.cursor})
    elif args.cmd == "locks":
        st, body, _ = ipc_call("locks", {"batch": args.batch} if args.batch else {})
    elif args.cmd == "release-lock":
        st, body, _ = ipc_call("release_lock", {"lock_id": args.lock_id})
    elif args.cmd == "incident":
        st, body, _ = ipc_call("incident", {"batch": args.batch})
    elif args.cmd == "post":
        try:
            allocs = json.loads(args.allocations)
        except json.JSONDecodeError as exc:
            err = {"error": "invalid_allocations_json", "detail": str(exc)}
            sys.stderr.write(f"HTTP 400\n{json.dumps(err, indent=2, sort_keys=True)}\n")
            sys.exit(1)
        if args.if_match:
            hdrs["If-Match"] = args.if_match
        st, body, _ = ipc_call("post", {"batch": args.batch, "allocations": allocs}, hdrs)
    elif args.cmd == "amend":
        if args.if_match:
            hdrs["If-Match"] = args.if_match
        st, body, _ = ipc_call(
            "amend",
            {
                "batch": args.batch,
                "shard_id": args.shard,
                "expected_mib": args.expected_mib,
                "target_mib": args.target_mib,
            },
            hdrs,
        )
    elif args.cmd == "confirm":
        if args.if_match:
            hdrs["If-Match"] = args.if_match
        st, body, _ = ipc_call("confirm", {"batch": args.batch}, hdrs)
    else:
        sys.exit(2)

    if st != 200:
        sys.stderr.write(f"HTTP {st}\n{json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True)}\n")
        sys.exit(1)

    sys.stdout.write(json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
