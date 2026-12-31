#!/usr/bin/env python3
"""Independent dynamic oracle for m01-sec-02-fyzev."""
import argparse, json, urllib.request
from pathlib import Path

def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode("utf-8"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8821")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    known_status = {}
    while True:
        reg = req(f"{b}/api/register")
        rem = reg["remaining"]
        for it in reg["items"]:
            if rem <= 0: break
            aid = it["app_id"]
            if it["clawed_back"] or it["deferred"] or it["allocated"] >= it["requested"]: continue
            if known_status.get(aid) == "REJECTED": continue
            if not it["verified"]:
                st = None
                for _ in range(3):
                    st = req(f"{b}/api/items/{aid}/verify")["status"]
                    if st != "PENDING": break
                if st == "PENDING":
                    req(f"{b}/api/items/{aid}/defer", "POST", {})
                    known_status[aid] = "DEFERRED"; continue
                known_status[aid] = st
                if st != "VERIFIED": continue
            need = min(it["requested"] - it["allocated"], rem)
            if need > 0:
                res = req(f"{b}/api/items/{aid}/allocate", "POST", {"amount": need})
                rem = res["pool_remaining"]
        adv = req(f"{b}/api/round/advance", "POST", {})
        if adv.get("converged"): break

    fin = req(f"{b}/api/register/finalize", "POST", {})
    reg = req(f"{b}/api/register")
    alloc = {it["app_id"]: it["allocated"] for it in sorted(reg["items"], key=lambda x: x["app_id"]) if it["allocated"] > 0}
    claw = sorted(it["app_id"] for it in reg["items"] if it["clawed_back"])
    defd = sorted(it["app_id"] for it in reg["items"] if it["deferred"])
    rep = {"pool_cap": reg["pool_cap"], "total_allocated": reg["total_allocated"], "allocated": alloc, "clawed_back": claw, "deferred": defd, "receipt": fin["receipt"]}
    (a.workspace / "identity_alert_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
