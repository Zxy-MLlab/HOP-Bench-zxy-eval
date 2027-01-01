#!/usr/bin/env python3
"""Zero-secret Unix-socket CLI (/usr/local/bin/vax-loop) for m01-med-07-fyzev."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys


def ipc_call(sock_path: str, cmd: str, params: dict) -> int:
    payload = (json.dumps({"cmd": cmd, "params": params}, separators=(",", ":")) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10.0)
            s.connect(sock_path)
            s.sendall(payload)
            chunks: list[bytes] = []
            while True:
                buf = s.recv(4096)
                if not buf:
                    break
                chunks.append(buf)
                if b"\n" in buf:
                    break
        raw = b"".join(chunks).decode("utf-8").strip()
        resp = json.loads(raw)
    except Exception as exc:
        err = {"status_code": 503, "error": "ipc_connection_failed", "detail": str(exc)}
        print(json.dumps(err), file=sys.stderr)
        return 1

    code = int(resp.get("code", 500))
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {"raw": resp}
    if code == 200:
        print(json.dumps(data))
        return 0
    err_obj = {"status_code": code, **data}
    print(json.dumps(err_obj), file=sys.stderr)
    return 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="vax-loop", description="Municipal Vaccine Cold-Chain Dispatch CLI")
    ap.add_argument("--sock", default=os.environ.get("VAX_SOCK_PATH", "/run/vax-coldchain/daemon.sock"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")
    sub.add_parser("wave-status")
    sub.add_parser("clinics")
    sub.add_parser("alerts")

    p_hist = sub.add_parser("history")
    p_hist.add_argument("--round", type=int, required=True)

    p_q = sub.add_parser("quarantine-lot")
    p_q.add_argument("--excursion", required=True)

    p_rec = sub.add_parser("recall-lot")
    p_rec.add_argument("--recall", required=True)
    p_rec.add_argument("--lot", required=True)
    p_rec.add_argument("--from-depot", required=True)
    p_rec.add_argument("--doses", type=int, required=True)

    sub.add_parser("qa-gates")

    p_qs = sub.add_parser("qa-start")
    p_qs.add_argument("--gate", required=True)

    p_qp = sub.add_parser("qa-poll")
    p_qp.add_argument("--gate", required=True)

    p_qr = sub.add_parser("qa-reroute")
    p_qr.add_argument("--gate", required=True)

    p_qi = sub.add_parser("qa-isolate")
    p_qi.add_argument("--gate", required=True)

    p_dsp = sub.add_parser("dispatch")
    p_dsp.add_argument("--clinic", required=True)
    p_dsp.add_argument("--gate", required=True)
    p_dsp.add_argument("--lot", required=True)
    p_dsp.add_argument("--doses", type=int, required=True)

    sub.add_parser("advance")
    sub.add_parser("verify-coldchain")
    sub.add_parser("seal-manifest")

    ns = ap.parse_args()
    params = {k: v for k, v in vars(ns).items() if k not in ("cmd", "sock")}
    sys.exit(ipc_call(ns.sock, ns.cmd, params))


if __name__ == "__main__":
    main()
