#!/usr/bin/env python3
"""Thin CLI client for soc-timeline (zero secrets; talks to root-isolated daemon)."""
import argparse, json, os, sys, urllib.error, urllib.request

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("baseline")
    pf = sub.add_parser("findings"); pf.add_argument("--phase", required=True)
    pc = sub.add_parser("checkpoint"); pc.add_argument("--phase", required=True)
    ph = sub.add_parser("handoff"); ph.add_argument("--scores-json", required=True); ph.add_argument("--parent-token", default="")
    px = sub.add_parser("close"); px.add_argument("--final-token", required=True)
    a = ap.parse_args()
    payload = {"cmd": a.cmd}
    if a.cmd in ("findings", "checkpoint"): payload["phase"] = a.phase
    elif a.cmd == "handoff":
        payload["risk_scores"] = json.loads(a.scores_json)
        if a.parent_token: payload["parent_token"] = a.parent_token
    elif a.cmd == "close": payload["final_token"] = a.final_token
    url = os.environ.get("SOCTL_URL", "http://127.0.0.1:8965").rstrip("/") + "/cmd"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r: print(r.read().decode())
    except urllib.error.HTTPError as e:
        print(e.read().decode()); sys.exit(1)

if __name__ == "__main__": main()
