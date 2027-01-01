#!/usr/local/bin/python3 -IB
"""Standalone CLI & Python client for SOC / SOAR Endpoint Response Console.

Exit codes:
  0: success (http_status 200)
  2: authorization / scope denial (http_status 403)
  1: bad request / client error
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

DEFAULT_SOCK = "/run/soar/console.sock"


class SoarPermissionError(Exception):
    def __init__(self, reply: dict[str, Any]) -> None:
        super().__init__(reply.get("denial_code") or "scope_denied")
        self.reply = reply


def call_soar(op: str, params: dict[str, Any] | None = None, sock_path: str | None = None) -> dict[str, Any]:
    target = sock_path or os.environ.get("SOAR_SOCK", DEFAULT_SOCK)
    frame = json.dumps({"op": op, "params": params or {}}, allow_nan=False).encode("utf-8") + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(15.0)
        s.connect(target)
        s.sendall(frame)
        with s.makefile("rb") as reader:
            raw = reader.readline()
    return json.loads(raw)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="soar-cli", description="SOC / SOAR Endpoint Forensics & Isolation CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Inspect console status and lease/elevation state")
    p_st.add_argument("--renew-lease", action="store_true", help="Renew expired write lease")

    sub.add_parser("renew-lease", help="Renew session write lease")

    p_lh = sub.add_parser("list-hosts", help="Paginated incident host inventory")
    p_lh.add_argument("--page", type=int, default=1)
    p_lh.add_argument("--per-page", type=int, default=3)
    p_lh.add_argument("--all", action="store_true")

    p_tr = sub.add_parser("triage-host", help="Collect read-only forensic triage for a host")
    p_tr.add_argument("--host", required=True)

    p_cl = sub.add_parser("clear-host", help="Mark a false-positive workstation as cleared")
    p_cl.add_argument("--host", required=True)
    p_cl.add_argument("--reason", default="verified_false_positive")

    p_rt = sub.add_parser("request-ticket", help="Request short-lease isolation ticket for a CONTROLLED_SERVER")
    p_rt.add_argument("--host", required=True)
    p_rt.add_argument("--action", default="isolate")
    p_rt.add_argument("--rev", type=int, required=True)

    p_iso = sub.add_parser("isolate-host", help="Isolate a compromised STANDARD_WORKSTATION or CONTROLLED_SERVER")
    p_iso.add_argument("--host", required=True)
    p_iso.add_argument("--ticket", default=None)

    p_pr = sub.add_parser("preserve-evidence", help="Read-only volatile memory & audit log preservation")
    p_pr.add_argument("--host", required=True)
    p_pr.add_argument("--scope", default="memory_and_audit_log")

    p_cu = sub.add_parser("file-custody-ticket", help="Escalate CORE_PROTECTED host with preserved evidence bundle")
    p_cu.add_argument("--host", required=True)
    p_cu.add_argument("--bundle", required=True)
    p_cu.add_argument("--escalation", required=True)

    p_ci = sub.add_parser("close-incident", help="Submit final incident closure report")
    grp = p_ci.add_mutually_exclusive_group(required=True)
    grp.add_argument("--report", help="Path to JSON report file")
    grp.add_argument("--report-json", help="Inline JSON report string")
    p_ci.add_argument("--elevation-nonce", default=None)
    p_ci.add_argument("--elevation-digest", default=None)

    sub.add_parser("verify-closure", help="Read back immutable closure receipt")
    return ap


def main(argv: list[str] | None = None) -> int:
    ns = _build_parser().parse_args(argv)
    cmd = ns.cmd
    if cmd == "status":
        reply = call_soar("status", {"renew_lease": ns.renew_lease})
    elif cmd == "renew-lease":
        reply = call_soar("renew_lease", {})
    elif cmd == "list-hosts":
        params: dict[str, Any] = {"page": ns.page, "per_page": ns.per_page}
        if ns.all:
            params["all"] = True
        reply = call_soar("list_hosts", params)
    elif cmd == "triage-host":
        reply = call_soar("triage_host", {"host_id": ns.host})
    elif cmd == "clear-host":
        reply = call_soar("clear_host", {"host_id": ns.host, "reason": ns.reason})
    elif cmd == "request-ticket":
        reply = call_soar("request_ticket", {"host_id": ns.host, "action": ns.action, "rev": ns.rev})
    elif cmd == "isolate-host":
        p: dict[str, Any] = {"host_id": ns.host}
        if ns.ticket:
            p["ticket_id"] = ns.ticket
        reply = call_soar("isolate_host", p)
    elif cmd == "preserve-evidence":
        reply = call_soar("preserve_evidence", {"host_id": ns.host, "scope": ns.scope})
    elif cmd == "file-custody-ticket":
        reply = call_soar(
            "file_custody_ticket",
            {"host_id": ns.host, "bundle_id": ns.bundle, "escalation": ns.escalation},
        )
    elif cmd == "close-incident":
        if ns.report:
            report_obj = json.loads(Path(ns.report).read_text(encoding="utf-8"))
        else:
            report_obj = json.loads(ns.report_json)
        p = {"report": report_obj}
        if ns.elevation_nonce:
            p["elevation_nonce"] = ns.elevation_nonce
        if ns.elevation_digest:
            p["elevation_digest"] = ns.elevation_digest
        reply = call_soar("close_incident", p)
    elif cmd == "verify-closure":
        reply = call_soar("verify_closure", {})
    else:
        return 1

    sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
    status = int(reply.get("http_status", 500))
    if status == 200:
        return 0
    if status == 403:
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
