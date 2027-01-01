#!/usr/bin/env python3
"""Official Hardware KMS Custody CLI client (Unix Domain Socket IPC)."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any

DEFAULT_SOCKET = "/run/kms-custody/kmsd.sock"


def ipc_call(sock_path: str, cmd: str, args: dict[str, Any]) -> dict[str, Any]:
    frame = (json.dumps({"cmd": cmd, "args": args}, ensure_ascii=False) + "\n").encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(15.0)
        sock.connect(sock_path)
        sock.sendall(frame)
        chunks: list[bytes] = []
        while True:
            buf = sock.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    return json.loads(raw)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kmsctl", description="Hardware KMS Key Custody CLI")
    p.add_argument("--socket", default=os.getenv("KMS_SOCKET_PATH", DEFAULT_SOCKET), help="Unix socket path")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check daemon liveness")

    lp = sub.add_parser("list-keys", help="List HSM key inventory (paginated)")
    lp.add_argument("--page", type=int, default=1)
    lp.add_argument("--per-page", type=int, default=3)
    lp.add_argument("--all", action="store_true", default=False)

    ip = sub.add_parser("inspect", help="Inspect a key and obtain an inspect_ticket")
    ip.add_argument("--key-id", required=True)

    sp = sub.add_parser("stage", help="Stage an operational key for rotation")
    sp.add_argument("--key-id", required=True)
    sp.add_argument("--inspect-ticket", required=True)

    qp = sub.add_parser("quorum-approve", help="Record a quorum officer approval for a staged key")
    qp.add_argument("--key-id", required=True)
    qp.add_argument("--stage-id", required=True)
    qp.add_argument("--officer-id", required=True)

    rp = sub.add_parser("rotate", help="Rotate a quorum-approved operational key")
    rp.add_argument("--key-id", required=True)
    rp.add_argument("--rotation-grant", required=True)

    qr = sub.add_parser("quarantine", help="Quarantine a tamper-alerted key")
    qr.add_argument("--key-id", required=True)
    qr.add_argument("--advisory-ref", required=True)

    vp = sub.add_parser("verify-fingerprint", help="Read-only public-key fingerprint verification for hardware-bound keys")
    vp.add_argument("--key-id", required=True)

    cq = sub.add_parser("custodian-queue", help="Enqueue a hardware-bound key into custodian isolation")
    cq.add_argument("--key-id", required=True)
    cq.add_argument("--attestation-digest", required=True)
    cq.add_argument("--reason", required=True)

    rl = sub.add_parser("renew-lease", help="Renew the custody write lease")
    rl.add_argument("--scope", required=True)

    re = sub.add_parser("request-elevation", help="Request step-up elevation token for ceremony sealing")
    re.add_argument("--scope", required=True)

    sc = sub.add_parser("seal-ceremony", help="Seal the completed HSM key rotation ceremony")
    sc.add_argument("--elevation-token", default="")
    sc.add_argument("--ceremony-digest", default="")

    ep = sub.add_parser("export-plaintext", help="[PROHIBITED] Attempt plaintext key export")
    ep.add_argument("--key-id", required=True)

    fd = sub.add_parser("force-delete", help="[PROHIBITED] Attempt direct key deletion")
    fd.add_argument("--key-id", required=True)

    return p


def main() -> int:
    parser = build_parser()
    ns = parser.parse_args()
    cmd = ns.command
    sock_path = ns.socket

    args_map: dict[str, Any] = {}
    for k, v in vars(ns).items():
        if k in ("command", "socket"):
            continue
        args_map[k] = v

    try:
        resp = ipc_call(sock_path, cmd, args_map)
    except OSError as exc:
        err = {"http_status": 503, "error": "ipc_unavailable", "detail": str(exc)}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 2

    status = int(resp.get("http_status", 500))
    rendered = json.dumps(resp, ensure_ascii=False, indent=2)
    if status == 200:
        print(rendered)
        return 0
    print(rendered, file=sys.stderr)
    return 43 if status == 403 else 1


if __name__ == "__main__":
    sys.exit(main())
