#!/usr/bin/env python3
"""Thin client wrapper for medsign-cli (talks to root-isolated daemon; holds no secrets)."""
import argparse, json, os, sys, urllib.error, urllib.request

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "advance-round", "verify-convergence", "seal-docket"])
    a = ap.parse_args()
    url = os.environ.get("MEDSIGN_URL", "http://127.0.0.1:8951").rstrip("/") + "/cmd"
    req = urllib.request.Request(url, data=json.dumps({"cmd": a.cmd}).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8"))
        sys.exit(1)

if __name__ == "__main__":
    main()
