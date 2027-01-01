#!/usr/bin/env python3
"""Official thin CLI client (/usr/local/bin/soc-loop) over Unix socket for m01-sec-16-fyzev."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys


def send_ipc(action: str, params: dict) -> int:
    sock_path = os.environ.get("SOC_LOOP_SOCK", "/run/soc-loop/daemon.sock")
    req = (json.dumps({"action": action, "params": params}) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(15.0)
            s.connect(sock_path)
            s.sendall(req)
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
    except OSError as exc:
        err = {"status_code": 503, "error": "daemon_ipc_unavailable", "detail": str(exc)}
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 1

    try:
        resp = json.loads(buf.decode("utf-8"))
        code = int(resp.get("status_code", 500))
        payload = resp.get("payload") if isinstance(resp.get("payload"), dict) else {"raw": resp}
    except Exception as exc:
        err = {"status_code": 502, "error": "malformed_daemon_response", "detail": str(exc)}
        print(json.dumps(err, sort_keys=True), file=sys.stderr)
        return 1

    if code == 200:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    out = {"status_code": code, **payload}
    print(json.dumps(out, sort_keys=True), file=sys.stderr)
    return 2 if code == 425 else 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="soc-loop", description="Enterprise SOC Triage Convergence CLI")
    sub = ap.add_subparsers(dest="action", required=True)

    sub.add_parser("health")
    sub.add_parser("shift-info")
    sub.add_parser("pods")
    sub.add_parser("fp-queue")

    p_hist = sub.add_parser("fp-history")
    p_hist.add_argument("--wave", type=int, default=None)

    sub.add_parser("revocations")

    p_rev = sub.add_parser("revoke-fp")
    p_rev.add_argument("--revocation", required=True)
    p_rev.add_argument("--fp", required=True)
    p_rev.add_argument("--source-pod", required=True)
    p_rev.add_argument("--rule-id", required=True)
    p_rev.add_argument("--alerts", type=int, required=True)
    p_rev.add_argument("--epoch", type=int, required=True)
    p_rev.add_argument("--etag", required=True)

    p_dis = sub.add_parser("dismiss-fp")
    p_dis.add_argument("--fp", required=True)
    p_dis.add_argument("--epoch", type=int, required=True)
    p_dis.add_argument("--etag", required=True)

    p_rea = sub.add_parser("reassign-capacity")
    p_rea.add_argument("--fp", required=True)
    p_rea.add_argument("--from-pod", required=True)
    p_rea.add_argument("--to-pod", required=True)
    p_rea.add_argument("--slots", type=int, required=True)
    p_rea.add_argument("--epoch", type=int, required=True)
    p_rea.add_argument("--etag", required=True)

    p_adv = sub.add_parser("advance")
    p_adv.add_argument("--epoch", type=int, required=True)
    p_adv.add_argument("--etag", required=True)

    sub.add_parser("verify-queue")

    p_cls = sub.add_parser("close-shift")
    p_cls.add_argument("--epoch", type=int, required=True)
    p_cls.add_argument("--etag", required=True)

    ns = ap.parse_args()
    params = {k: v for k, v in vars(ns).items() if k != "action" and v is not None}
    sys.exit(send_ipc(ns.action, params))


if __name__ == "__main__":
    main()
