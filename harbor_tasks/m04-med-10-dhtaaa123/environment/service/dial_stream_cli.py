#!/usr/bin/env python3
"""Zero-secret thin CLI client for dial-stream (m04-med-10-dhtaaa123)."""
from __future__ import annotations
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("DIAL_STREAM_URL", "http://127.0.0.1:9042").rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8"))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="dial-stream")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("session-open")
    sub.add_parser("centers")
    sub.add_parser("standards")

    p_q = sub.add_parser("quarter")
    p_q.add_argument("quarter_id")

    p_c = sub.add_parser("check-compliance")
    p_c.add_argument("--session-id", required=True)
    p_c.add_argument("--active", required=True, help="Comma-separated active center IDs")
    p_c.add_argument("--exceedances", required=True, help="Comma-separated exceedance center IDs")
    p_c.add_argument("--total-load", type=int, required=True)

    p_s = sub.add_parser("seal-audit")
    p_s.add_argument("--ticket", required=True)
    p_s.add_argument("--total-load", type=int, required=True)

    a = ap.parse_args()
    if a.cmd == "session-open":
        call("POST", "/cli/session-open", {})
    elif a.cmd == "centers":
        call("GET", "/cli/centers")
    elif a.cmd == "standards":
        call("GET", "/cli/standards")
    elif a.cmd == "quarter":
        call("GET", f"/cli/quarter/{a.quarter_id}")
    elif a.cmd == "check-compliance":
        active = [x.strip() for x in a.active.split(",") if x.strip()]
        exceed = [x.strip() for x in a.exceedances.split(",") if x.strip()]
        call("POST", "/cli/check-compliance", {
            "session_id": a.session_id,
            "active_centers": active,
            "exceedance_centers": exceed,
            "total_compliance_load": a.total_load,
        })
    elif a.cmd == "seal-audit":
        call("POST", "/cli/seal-audit", {
            "ticket": a.ticket,
            "total_compliance_load": a.total_load,
        })


if __name__ == "__main__":
    main()
