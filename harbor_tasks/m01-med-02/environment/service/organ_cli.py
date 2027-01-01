#!/usr/bin/env python3
"""Zero-secret thin CLI wrapper for organ-loop (talks to root-isolated daemon on 127.0.0.1:9006)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def _request(method: str, url: str, body: dict | None = None) -> None:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            obj = json.loads(raw)
        except Exception:
            obj = {"raw": raw}
        if isinstance(obj, dict) and "http_status" not in obj:
            obj["http_status"] = exc.code
        print(json.dumps(obj))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="organ-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # Core match commands
    sub.add_parser("rules")
    sub.add_parser("match-info")
    sub.add_parser("centers")
    p_dec_list = sub.add_parser("declines")
    p_dec_list.add_argument("--round", type=int, default=None)

    p_dec = sub.add_parser("record-decline")
    p_dec.add_argument("--organ", required=True)

    p_rev = sub.add_parser("revoke-allocation")
    p_rev.add_argument("--organ", required=True)
    p_rev.add_argument("--token", required=True)

    p_cas = sub.add_parser("cascade")
    p_cas.add_argument("--organ", required=True)
    p_cas.add_argument("--center", required=True)
    p_cas.add_argument("--candidate", required=True)

    sub.add_parser("advance")
    sub.add_parser("verify-match")
    sub.add_parser("lock-allocation")

    # Lab branch commands
    sub.add_parser("labs")
    p_lfeed = sub.add_parser("lab-feed")
    p_lfeed.add_argument("--lab", required=True)
    p_lfeed.add_argument("--cursor", type=int, default=0)

    p_lrer = sub.add_parser("lab-reroute")
    p_lrer.add_argument("--lab", required=True)
    p_lrer.add_argument("--lane", default="BACKUP-HLA-LANE")

    p_lack = sub.add_parser("lab-ack")
    p_lack.add_argument("--lab", required=True)
    p_lack.add_argument("--entry-count", type=int, required=True)
    p_lack.add_argument("--checksum-score", type=int, required=True)

    # Recheck queue commands
    sub.add_parser("rechecks")
    p_rproc = sub.add_parser("recheck-process")
    p_rproc.add_argument("--ticket", required=True)
    p_rtx = sub.add_parser("recheck-tx-status")
    p_rtx.add_argument("--ticket", required=True)
    p_revt = sub.add_parser("recheck-events")
    p_revt.add_argument("--ticket", required=True)
    p_rrer = sub.add_parser("recheck-reroute")
    p_rrer.add_argument("--ticket", required=True)
    p_rq = sub.add_parser("recheck-quarantine")
    p_rq.add_argument("--ticket", required=True)

    ns = ap.parse_args()
    base = os.environ.get("ORGAN_LOOP_URL", "http://127.0.0.1:9006").rstrip("/")

    if ns.cmd == "labs":
        _request("GET", f"{base}/api/clinical/labs")
    elif ns.cmd == "lab-feed":
        _request("GET", f"{base}/api/clinical/labs/{ns.lab}/feed?cursor={ns.cursor}")
    elif ns.cmd == "lab-reroute":
        _request("POST", f"{base}/api/clinical/labs/{ns.lab}/reroute", {"lane": ns.lane})
    elif ns.cmd == "lab-ack":
        _request(
            "POST",
            f"{base}/api/clinical/labs/{ns.lab}/ack",
            {"entry_count": ns.entry_count, "checksum_score": ns.checksum_score},
        )
    elif ns.cmd == "rechecks":
        _request("GET", f"{base}/api/clinical/rechecks")
    elif ns.cmd == "recheck-process":
        _request("POST", f"{base}/api/clinical/rechecks/{ns.ticket}/process", {})
    elif ns.cmd == "recheck-tx-status":
        _request("GET", f"{base}/api/clinical/rechecks/{ns.ticket}/tx_status")
    elif ns.cmd == "recheck-events":
        _request("GET", f"{base}/api/clinical/rechecks/{ns.ticket}/events")
    elif ns.cmd == "recheck-reroute":
        _request("POST", f"{base}/api/clinical/rechecks/{ns.ticket}/reroute", {})
    elif ns.cmd == "recheck-quarantine":
        _request("POST", f"{base}/api/clinical/rechecks/{ns.ticket}/quarantine", {})
    else:
        args: dict = {}
        if ns.cmd == "declines" and ns.round is not None:
            args["round"] = ns.round
        elif ns.cmd == "record-decline":
            args["organ"] = ns.organ
        elif ns.cmd == "revoke-allocation":
            args["organ"] = ns.organ
            args["token"] = ns.token
        elif ns.cmd == "cascade":
            args["organ"] = ns.organ
            args["center"] = ns.center
            args["candidate"] = ns.candidate
        _request("POST", f"{base}/cmd", {"cmd": ns.cmd, "args": args})


if __name__ == "__main__":
    main()
