#!/usr/bin/env python3
"""Thin CLI client for bond-archive (zero secrets; talks to root-isolated daemon)."""
import argparse, json, os, sys, urllib.error, urllib.request

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("register")
    pv = sub.add_parser("volume"); pv.add_argument("--quarter", required=True)
    sub.add_parser("verify")
    ps = sub.add_parser("seal")
    ps.add_argument("--total", type=int, required=True)
    ps.add_argument("--cusips", required=True)
    a = ap.parse_args()
    payload = {"cmd": a.cmd}
    if a.cmd == "volume": payload["quarter"] = a.quarter
    elif a.cmd == "seal":
        payload["total_coupon_usd"] = a.total
        payload["active_cusips"] = [x.strip() for x in a.cusips.split(",") if x.strip()]
    url = os.environ.get("BOND_ARC_URL", "http://127.0.0.1:8962").rstrip("/") + "/cmd"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8")); sys.exit(1)

if __name__ == "__main__": main()
