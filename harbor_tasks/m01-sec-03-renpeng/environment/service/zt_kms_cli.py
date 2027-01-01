#!/usr/bin/env python3
"""Zero-secret thin CLI client for zt-kms (Unix domain socket /run/zt-kms/control.sock)."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys


def rpc_call(sock_path: str, cmd: str, args: dict) -> tuple[int, dict]:
    payload = (json.dumps({"cmd": cmd, "args": args}) + "\n").encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(15.0)
        s.connect(sock_path)
        s.sendall(payload)
        chunks: list[bytes] = []
        while True:
            buf = s.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        return 1, {"error": "empty_daemon_response"}
    envelope = json.loads(raw)
    return int(envelope.get("exit_code", 1)), envelope.get("body") or {}


def add_epoch_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--epoch", type=int, required=True, help="Live cluster policy_epoch")
    p.add_argument("--etag", type=str, required=True, help="Live cluster policy_etag")


def main() -> None:
    ap = argparse.ArgumentParser(prog="zt-kms", description="Zero-Trust Micro-Segmentation & KMS Rotation CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")
    sub.add_parser("state")
    sub.add_parser("zones")
    sub.add_parser("stage-brief")
    sub.add_parser("certs")
    sub.add_parser("attest-list")

    p_poll = sub.add_parser("attest-poll")
    p_poll.add_argument("--ticket", required=True)

    p_seg = sub.add_parser("seg-apply")
    p_seg.add_argument("--zone", required=True)
    p_seg.add_argument("--target", required=True, choices=["EXPOSED", "MONITORED", "QUARANTINED", "ISOLATED"])
    add_epoch_args(p_seg)

    p_rot = sub.add_parser("kms-rotate")
    p_rot.add_argument("--zone", required=True)
    p_rot.add_argument("--key-gen", type=int, required=True)
    add_epoch_args(p_rot)

    p_rev = sub.add_parser("cert-revoke")
    p_rev.add_argument("--zone", required=True)
    p_rev.add_argument("--serial", required=True)
    p_rev.add_argument("--fingerprint", required=True)
    p_rev.add_argument("--reason", required=True)
    add_epoch_args(p_rev)

    p_att = sub.add_parser("attest-resolve")
    p_att.add_argument("--ticket", required=True)
    p_att.add_argument("--action", required=True, choices=["APPROVE", "REROUTE", "QUARANTINE"])
    add_epoch_args(p_att)

    p_adv = sub.add_parser("stage-advance")
    add_epoch_args(p_adv)

    p_seal = sub.add_parser("seal")
    add_epoch_args(p_seal)

    ns = ap.parse_args()
    args: dict = {}
    if ns.cmd == "attest-poll":
        args = {"ticket": ns.ticket}
    elif ns.cmd == "seg-apply":
        args = {"zone": ns.zone, "target": ns.target, "epoch": ns.epoch, "etag": ns.etag}
    elif ns.cmd == "kms-rotate":
        args = {"zone": ns.zone, "key_gen": ns.key_gen, "epoch": ns.epoch, "etag": ns.etag}
    elif ns.cmd == "cert-revoke":
        args = {
            "zone": ns.zone,
            "serial": ns.serial,
            "fingerprint": ns.fingerprint,
            "reason": ns.reason,
            "epoch": ns.epoch,
            "etag": ns.etag,
        }
    elif ns.cmd == "attest-resolve":
        args = {"ticket": ns.ticket, "action": ns.action, "epoch": ns.epoch, "etag": ns.etag}
    elif ns.cmd in ("stage-advance", "seal"):
        args = {"epoch": ns.epoch, "etag": ns.etag}

    sock_path = os.environ.get("ZT_KMS_SOCK", "/run/zt-kms/control.sock")
    try:
        code, body = rpc_call(sock_path, ns.cmd, args)
    except Exception as exc:
        print(json.dumps({"error": "daemon_unreachable", "detail": str(exc)}, indent=2))
        sys.exit(1)

    print(json.dumps(body, indent=2))
    if code != 0:
        sys.exit(code)


if __name__ == "__main__":
    main()
