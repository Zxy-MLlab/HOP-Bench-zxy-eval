#!/usr/bin/env python3
"""Zero-secret thin CLI client for bld-stream (m04-med-12-lh)."""
from __future__ import annotations
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("BLD_STREAM_URL", "http://127.0.0.1:9044").rstrip("/")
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
    ap = argparse.ArgumentParser(prog="bld-stream")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("recon-start")
    sub.add_parser("satellites")
    sub.add_parser("tariffs")

    p_per = sub.add_parser("period")
    p_per.add_argument("period_id")

    p_v = sub.add_parser("validate-wastage")
    p_v.add_argument("--recon-id", required=True)
    p_v.add_argument("--active", required=True)
    p_v.add_argument("--total-issued", type=int, required=True)

    p_a = sub.add_parser("attest")
    p_a.add_argument("--val-token", required=True)
    p_a.add_argument("--total-wastage-cost-usd", type=int, required=True)

    a = ap.parse_args()
    if a.cmd == "recon-start":
        call("POST", "/cli/recon-start", {})
    elif a.cmd == "satellites":
        call("GET", "/cli/satellites")
    elif a.cmd == "tariffs":
        call("GET", "/cli/tariffs")
    elif a.cmd == "period":
        call("GET", f"/cli/period/{a.period_id}")
    elif a.cmd == "validate-wastage":
        active = [x.strip() for x in a.active.split(",") if x.strip()]
        call("POST", "/cli/validate-wastage", {
            "recon_id": a.recon_id,
            "active_satellites": active,
            "total_issued_units": a.total_issued,
        })
    elif a.cmd == "attest":
        call("POST", "/cli/attest", {
            "val_token": a.val_token,
            "total_wastage_cost_usd": a.total_wastage_cost_usd,
        })


if __name__ == "__main__":
    main()
