#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("GRANTS_URL", "http://127.0.0.1:8791").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "grants_allocation_report.json"

def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read().decode())

def run_oracle():
    allocated, clawed, deferred, verified = {}, [], [], set()
    while True:
        st, pool = req("GET", "/api/pool"); assert st == 200
        if pool["global_converged"]: break
        rem = int(pool["remaining_usd"])
        _, gl = req("GET", "/api/grants")
        for g in gl["grants"]:
            gid = g["grant_id"]
            if g["status"] == "CLAWBACK_REQUIRED":
                assert req("POST", f"/api/grants/{gid}/clawback", {})[0] == 200
                rem += int(g["allocated_usd"]); allocated.pop(gid, None); clawed.append(gid)
        # First top up any partially allocated higher-priority grants, then waitlist grants in strict priority order
        for g in gl["grants"]:
            if rem <= 0: break
            gid = g["grant_id"]
            if g["status"] == "ALLOCATED" and int(g["allocated_usd"]) < int(g["requested_usd"]):
                add = min(rem, int(g["requested_usd"]) - int(g["allocated_usd"]))
                assert req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": add})[0] == 200
                allocated[gid] = int(g["allocated_usd"]) + add; rem -= add
                continue
            if g["status"] != "WAITLIST": continue
            kyc = "VERIFIED" if gid in verified else None
            if kyc is None:
                for _ in range(3):
                    _, kr = req("GET", f"/api/grants/{gid}/kyc")
                    kyc = kr["kyc_status"]
                    if kyc == "VERIFIED":
                        verified.add(gid)
                        break
            if kyc == "PENDING_KYC":
                assert req("POST", f"/api/grants/{gid}/defer", {"reason": "stalled_kyc"})[0] == 200
                deferred.append(gid); continue
            amt = min(rem, int(g["requested_usd"]))
            assert req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": amt})[0] == 200
            allocated[gid] = amt; rem -= amt
        sa, adv = req("POST", "/api/rounds/advance", {}); assert sa == 200
        if adv.get("global_converged"): break
    REP.write_text(json.dumps({
        "pool_cap_usd": 250000, "total_allocated_usd": sum(allocated.values()),
        "allocated_grants": dict(sorted(allocated.items())),
        "clawed_back_grants": sorted(set(clawed)), "deferred_grants": sorted(set(deferred)),
    }, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": run_oracle()
