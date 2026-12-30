#!/usr/bin/env python3
"""Thin client wrapper for freezer-sql (talks to root-isolated daemon; holds no secrets)."""
import argparse, json, os, sys, urllib.error, urllib.request

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="act", required=True)
    sub.add_parser("inspect")
    p_alloc = sub.add_parser("allocate")
    p_alloc.add_argument("--rack", required=True)
    p_alloc.add_argument("--delta", type=int, required=True)
    sub.add_parser("lock")
    a = ap.parse_args()
    payload = {"act": a.act}
    if a.act == "allocate":
        payload["rack"] = a.rack
        payload["delta"] = a.delta
    url = os.environ.get("FREEZER_URL", "http://127.0.0.1:8952").rstrip("/") + "/cmd"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8"))
        sys.exit(1)

if __name__ == "__main__": main()
