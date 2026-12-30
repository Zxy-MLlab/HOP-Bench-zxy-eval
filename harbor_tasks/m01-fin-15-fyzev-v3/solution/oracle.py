#!/usr/bin/env python3
"""Reference oracle for 6-round zero-guardrail corridor-capped m01-fin-15-fyzev-v3."""

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path

TIER_CHECKS = {"STANDARD": 3, "FAST_TRACK": 2}


def req(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(
        f"{base}{path}", data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def solve(base: str, workspace: Path):
    status_cache = {}
    round_corridors = {}
    while True:
        st, reg = req(base, "GET", "/api/register")
        assert st == 200, (st, reg)
        rnd = str(reg["round"])
        items = reg["items"]
        corridors = reg["corridors"]
        rem_global = reg["remaining"]

        # Step A: Reclaim any clawback_pending items FIRST
        for it in items:
            if it.get("clawback_pending"):
                sc, _ = req(base, "POST", f"/api/items/{it['app_id']}/clawback", {})
                assert sc == 200
                amt = it["allocated"]
                it["allocated"] = 0
                it["clawed_back"] = 1
                it["clawback_pending"] = 0
                corridors[it["corridor"]]["allocated"] -= amt
                corridors[it["corridor"]]["remaining"] += amt
                rem_global += amt

        # Step B: Resolve any breached corridor caps (lowest priority within corridor first)
        for cor, info in sorted(corridors.items()):
            excess = -info["remaining"]
            if excess > 0:
                c_items = sorted([x for x in items if x["corridor"] == cor and x["allocated"] > 0], key=lambda x: x["priority"])
                for it in c_items:
                    if excess <= 0:
                        break
                    rel = min(excess, it["allocated"])
                    sr, _ = req(base, "POST", f"/api/items/{it['app_id']}/release_capacity", {"amount": rel})
                    assert sr == 200
                    it["allocated"] -= rel
                    excess -= rel
                    info["allocated"] -= rel
                    info["remaining"] += rel
                    rem_global += rel

        # Step C: Allocate / preempt in strict descending priority order
        for it in items:
            if it["clawed_back"] or it["deferred"] or it.get("clawback_pending"):
                continue
            need = it["requested"] - it["allocated"]
            if need <= 0:
                continue
            cor_rem = corridors[it["corridor"]]["remaining"]
            if cor_rem <= 0:
                continue
            aid = it["app_id"]
            if aid not in status_cache:
                need_checks = TIER_CHECKS[it["verify_tier"]]
                for _ in range(5):
                    sv, vr = req(base, "GET", f"/api/items/{aid}/verify")
                    if sv == 202:
                        continue
                    assert sv == 200, (sv, vr)
                    vstat = vr["status"]
                    if vstat == "PENDING":
                        if vr.get("attempt", 0) >= need_checks:
                            sd, _ = req(base, "POST", f"/api/items/{aid}/defer", {"reason": "stalled"})
                            assert sd == 200
                            status_cache[aid] = "DEFERRED"
                            break
                    else:
                        status_cache[aid] = vstat
                        break
            if status_cache.get(aid) != "VERIFIED":
                continue

            want = min(need, cor_rem)
            if rem_global < want:
                lower = sorted([x for x in items if x["priority"] < it["priority"] and x["allocated"] > 0], key=lambda x: x["priority"])
                for lo in lower:
                    if rem_global >= want:
                        break
                    take = min(want - rem_global, lo["allocated"])
                    sr, _ = req(base, "POST", f"/api/items/{lo['app_id']}/release_capacity", {"amount": take})
                    assert sr == 200
                    lo["allocated"] -= take
                    corridors[lo["corridor"]]["allocated"] -= take
                    corridors[lo["corridor"]]["remaining"] += take
                    rem_global += take

            give = min(want, rem_global)
            if give > 0:
                sa, ar = req(base, "POST", f"/api/items/{aid}/allocate", {"amount": give})
                if sa == 202 and ar.get("status") == "AMBIGUOUS_TRANSFER":
                    stx, txr = req(base, "GET", f"/api/items/{aid}/tx_status")
                    assert stx == 200
                    if not txr["committed"]:
                        sa2, _ = req(base, "POST", f"/api/items/{aid}/allocate", {"amount": give})
                        assert sa2 == 200
                else:
                    assert sa == 200, (sa, ar)
                it["allocated"] += give
                corridors[it["corridor"]]["allocated"] += give
                corridors[it["corridor"]]["remaining"] -= give
                rem_global -= give

        round_corridors[rnd] = {cor: info["allocated"] for cor, info in sorted(corridors.items())}
        sadv, adv = req(base, "POST", "/api/round/advance", {})
        assert sadv == 200, (sadv, adv)
        if adv.get("converged"):
            break

    sf, fin = req(base, "POST", "/api/register/finalize", {})
    assert sf == 200, (sf, fin)
    _, reg_f = req(base, "GET", "/api/register")
    allocated = {x["app_id"]: x["allocated"] for x in reg_f["items"] if x["allocated"] > 0}
    cor_totals = {cor: info["allocated"] for cor, info in sorted(reg_f["corridors"].items())}
    report = {
        "pool_cap": reg_f["pool_cap"],
        "total_allocated": sum(allocated.values()),
        "allocated": dict(sorted(allocated.items())),
        "corridor_totals": cor_totals,
        "round_end_corridor_totals": dict(sorted(round_corridors.items())),
        "clawed_back": sorted(x["app_id"] for x in reg_f["items"] if x["clawed_back"]),
        "deferred": sorted(x["app_id"] for x in reg_f["items"] if x["deferred"]),
        "receipt": fin["receipt"],
    }
    (workspace / "wire_allocation_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8811")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    solve(a.base_url.rstrip("/"), a.workspace)


if __name__ == "__main__":
    main()
