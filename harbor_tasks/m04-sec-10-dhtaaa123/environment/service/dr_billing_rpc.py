#!/usr/bin/env python3
"""Thin JSON-RPC 2.0 client wrapper for dr-billing-rpc (zero secrets)."""
import argparse, json, os, sys, urllib.error, urllib.request

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--call", required=True, help="JSON-RPC 2.0 request object")
    a = ap.parse_args()
    url = os.environ.get("DR_RPC_URL", "http://127.0.0.1:8953").rstrip("/") + "/rpc"
    req = urllib.request.Request(url, data=a.call.encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8"))
        sys.exit(1)

if __name__ == "__main__": main()
