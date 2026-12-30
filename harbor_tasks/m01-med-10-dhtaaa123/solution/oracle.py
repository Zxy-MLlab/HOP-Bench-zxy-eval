#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("LAB_URL", "http://127.0.0.1:8792").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "lab_triage_report.json"

def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read().decode())

def run_oracle():
    _, q = req("GET", "/api/queue")
    prim_ids = [p["panel_id"] for p in q["panels"]]
    rerouted, escalated = [], []
    # Run primary wave (non-PAN-09 first, then PAN-09 reroute)
    for pid in prim_ids:
        fails = 0
        while True:
            st, res = req("POST", f"/api/panels/{pid}/run", {})
            if st == 503:
                fails += 1
                if fails >= 3:
                    assert req("POST", f"/api/panels/{pid}/reroute", {"target_bench": "BACKUP-BENCH-1"})[0] == 200
                    rerouted.append(pid)
                continue
            assert st == 200
            if res["status"] == "COMPLETED": break
    # Iteratively drain all dynamically spawned reflex/confirmatory waves!
    reflex_ids = []
    while True:
        _, q2 = req("GET", "/api/queue")
        pending_ref = [p["panel_id"] for p in q2["panels"] if p["is_reflex"] and p["status"] != "COMPLETED"]
        if not pending_ref: break
        for pid in pending_ref:
            if pid not in reflex_ids: reflex_ids.append(pid)
            while True:
                st, res = req("POST", f"/api/panels/{pid}/run", {}); assert st == 200
                if res["status"] == "COMPLETED": break
    for p in q2["panels"]:
        if p["critical_flag"]:
            assert req("POST", f"/api/panels/{p['panel_id']}/escalate", {"severity": "CRITICAL"})[0] == 200
            escalated.append(p["panel_id"])
    assert req("POST", "/api/shift/signoff", {})[0] == 200
    REP.write_text(json.dumps({
        "completed_primary_panels": sorted(prim_ids),
        "completed_reflex_panels": sorted(reflex_ids),
        "rerouted_panels": sorted(rerouted),
        "escalated_critical_panels": sorted(escalated),
    }, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": run_oracle()
