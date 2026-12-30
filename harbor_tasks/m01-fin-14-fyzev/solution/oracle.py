#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("GRANTS_URL", "http://127.0.0.1:8791").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "grants_allocation_report.json"
TIER_CHECKS = {"STANDARD": 3, "EXPEDITED": 2}


def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def run_oracle():
    verified_cache = set()
    round_totals = {}
    while True:
        s, pool = req("GET", "/api/pool")
        assert s == 200
        if pool["global_converged"]:
            break
        rnd = str(pool["round"])
        s, gs = req("GET", "/api/grants")
        assert s == 200
        grants = gs["grants"]

        # Step A: Clawbacks FIRST
        for g in grants:
            if g["status"] == "CLAWBACK_REQUIRED":
                sc, _ = req("POST", f"/api/grants/{g['grant_id']}/clawback", {})
                assert sc == 200
                pool["allocated_usd"] -= g["allocated_usd"]
                g["status"] = "CLAWED_BACK"
                g["allocated_usd"] = 0

        cap = pool["pool_cap_usd"]
        alloc = pool["allocated_usd"]
        # Step B: Unwind if still over-allocated
        if alloc > cap:
            over = alloc - cap
            allocated_rev = sorted([g for g in grants if g["status"] == "ALLOCATED" and g["allocated_usd"] > 0], key=lambda x: x["priority"])
            for g in allocated_rev:
                if over <= 0:
                    break
                cut = min(over, g["allocated_usd"])
                new_amt = g["allocated_usd"] - cut
                assert req("POST", f"/api/grants/{g['grant_id']}/reduce", {"new_amount_usd": new_amt})[0] == 200
                over -= cut
                alloc -= cut
                g["allocated_usd"] = new_amt
                g["status"] = "WAITLIST" if new_amt == 0 else "ALLOCATED"
        elif alloc < cap:
            rem = cap - alloc
            for g in grants:
                if rem <= 0:
                    break
                if g["status"] not in ("WAITLIST", "ALLOCATED"):
                    continue
                need = g["requested_usd"] - g["allocated_usd"]
                if need <= 0:
                    continue
                gid = g["grant_id"]
                if gid not in verified_cache:
                    st_kyc = None
                    need_checks = TIER_CHECKS[g["kyc_tier"]]
                    for _ in range(5):
                        sk, kr = req("GET", f"/api/grants/{gid}/kyc")
                        assert sk == 200
                        st_kyc = kr["kyc_status"]
                        if st_kyc == "VERIFIED":
                            verified_cache.add(gid)
                            break
                        if st_kyc == "PENDING_KYC" and kr.get("attempt", 0) >= need_checks:
                            assert req("POST", f"/api/grants/{gid}/defer", {"reason": "persistent_pending_kyc"})[0] == 200
                            break
                    if st_kyc != "VERIFIED":
                        continue
                give = min(rem, need)
                sa, ar = req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": give})
                if sa == 202 and ar.get("status") == "AMBIGUOUS_TRANSFER":
                    stx, txr = req("GET", f"/api/grants/{gid}/tx_status")
                    assert stx == 200
                    if not txr["committed"]:
                        sa2, _ = req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": give})
                        assert sa2 == 200
                else:
                    assert sa == 200, (sa, ar)
                rem -= give
                alloc += give

        round_totals[rnd] = alloc
        sadv, adv = req("POST", "/api/rounds/advance", {})
        assert sadv == 200, (sadv, adv)
        if adv.get("global_converged"):
            break

    _, pool_f = req("GET", "/api/pool")
    _, gs_f = req("GET", "/api/grants")
    allocated = {g["grant_id"]: g["allocated_usd"] for g in gs_f["grants"] if g["allocated_usd"] > 0}
    clawed = sorted(g["grant_id"] for g in gs_f["grants"] if g["status"] == "CLAWED_BACK")
    deferred = sorted(g["grant_id"] for g in gs_f["grants"] if g["status"] == "DEFERRED")
    REP.write_text(json.dumps({
        "pool_cap_usd": pool_f["pool_cap_usd"],
        "total_allocated_usd": sum(allocated.values()),
        "allocated_grants": dict(sorted(allocated.items())),
        "round_end_allocated_usd": dict(sorted(round_totals.items())),
        "clawed_back_grants": clawed,
        "deferred_grants": deferred,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
