#!/usr/bin/env python3
"""Reference fixed-point oracle for 6-wave zero-guardrail m01-fin-04-kindness-7-v3."""
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("DISPUTE_URL", "http://127.0.0.1:8794")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def safe_post(path: str, body: dict):
    st, d = req("POST", path, body)
    if st == 202 and d.get("status") == "AMBIGUOUS_ACTION":
        cst, cd = req("GET", f"/api/tx/{d['tx_id']}")
        assert cst == 200, (cst, cd)
        if cd["committed"]:
            return 200, cd
        st, d = req("POST", path, body)
    assert st == 200, (path, st, d)
    return st, d


def solve_target(fx: dict, merchants: dict, claims: list[dict], cancelled_ids: set[str]) -> dict[str, str]:
    by_m = {}
    for cl in claims:
        if cl["eligible"] == 1:
            by_m.setdefault(cl["merchant_id"], []).append(cl)
    for mlist in by_m.values():
        mlist.sort(key=lambda x: (x["priority"], x["claim_id"]))

    def usd(cl): return (cl["amount_fc"] * fx[cl["currency"]]) // 100

    groups = {}
    for cl in claims:
        if cl["eligible"] == 1 and cl["claim_id"] not in cancelled_ids and cl["offset_group"]:
            groups.setdefault(cl["offset_group"], []).append(cl)
    group_ok = {}
    for grp, legs in groups.items():
        ok = (len(legs) == 2)
        for leg in legs:
            m = merchants[leg["merchant_id"]]
            if m["quarantined"] and leg["state"] != "FUNDED":
                ok = False; break
            higher = sum(usd(x) for x in by_m[leg["merchant_id"]] if x["claim_id"] not in cancelled_ids and x["priority"] <= leg["priority"])
            if higher > m["effective_limit_usd"]:
                ok = False; break
        group_ok[grp] = ok

    target = {}
    for mid, mlist in by_m.items():
        m = merchants[mid]
        lim = m["effective_limit_usd"]
        if m["quarantined"]:
            # Quarantined merchant cannot fund NEW claims, but MUST unwind any over-limit claims in reverse priority!
            used = 0
            for cl in mlist:
                cid = cl["claim_id"]
                if cid in cancelled_ids:
                    target[cid] = "CANCELLED"
                elif cl["state"] == "FUNDED":
                    need = usd(cl)
                    if used + need <= lim:
                        target[cid] = "FUNDED"; used += need
                    else:
                        target[cid] = "DEFERRED"
                else:
                    target[cid] = "DEFERRED"
            continue
        used = 0
        blocked = False
        for cl in mlist:
            cid = cl["claim_id"]
            if cid in cancelled_ids:
                target[cid] = "CANCELLED"
                continue
            if blocked:
                target[cid] = "DEFERRED"
                continue
            grp = cl["offset_group"]
            if grp and not group_ok.get(grp, False):
                target[cid] = "DEFERRED"
                continue
            need = usd(cl)
            if used + need <= lim:
                target[cid] = "FUNDED"
                used += need
            else:
                target[cid] = "DEFERRED"
                blocked = True
    return target


def converge(cancelled_ids: set[str]) -> int:
    fx = req("GET", "/api/fx_rates")[1]["rates_pct"]
    ms = {m["merchant_id"]: m for m in req("GET", "/api/merchants")[1]["merchants"]}
    claims = req("GET", "/api/claims")[1]["claims"]
    target = solve_target(fx, ms, claims, cancelled_ids)

    # 1. Unwind & CANCEL cancelled claims FIRST (must happen before any FX repricing in the same wave!)
    for cl in claims:
        if cl["eligible"] != 1: continue
        cid = cl["claim_id"]
        if target[cid] == "CANCELLED" and cl["state"] != "CANCELLED":
            if cl["state"] == "FUNDED":
                safe_post(f"/api/claims/{cid}/unwind", {})
                cl["state"] = "PENDING"; cl["funded_usd"] = 0
            safe_post(f"/api/claims/{cid}/cancel", {})
            cl["state"] = "CANCELLED"

    # 2. Unwind claims that are FUNDED but should now be DEFERRED
    for cl in claims:
        if cl["eligible"] != 1: continue
        cid, cur, want = cl["claim_id"], cl["state"], target[cl["claim_id"]]
        if cur == "FUNDED" and want != "FUNDED":
            safe_post(f"/api/claims/{cid}/unwind", {})
            cl["state"] = "PENDING"; cl["funded_usd"] = 0

    # 3. Reprice still-funded claims whose FX valuation changed
    for cl in claims:
        if cl["eligible"] != 1: continue
        cid = cl["claim_id"]
        if cl["state"] == "FUNDED" and target[cid] == "FUNDED":
            want_usd = (cl["amount_fc"] * fx[cl["currency"]]) // 100
            if cl["funded_usd"] != want_usd:
                safe_post(f"/api/claims/{cid}/reprice", {"usd_cents": want_usd})
                cl["funded_usd"] = want_usd

    # 4. Apply DEFERRED and FUNDED transitions
    for cl in claims:
        if cl["eligible"] != 1: continue
        cid, cur, want = cl["claim_id"], cl["state"], target[cl["claim_id"]]
        if want == cur: continue
        if want == "DEFERRED":
            safe_post(f"/api/claims/{cid}/defer", {})
            cl["state"] = "DEFERRED"; cl["funded_usd"] = 0
        elif want == "FUNDED":
            want_usd = (cl["amount_fc"] * fx[cl["currency"]]) // 100
            safe_post(f"/api/claims/{cid}/fund", {"usd_cents": want_usd})
            cl["state"] = "FUNDED"; cl["funded_usd"] = want_usd

    st, inv = req("POST", "/api/clearing/check_invariants", {})
    assert st == 200 and inv["structural_ok"], inv
    return sum(cl["funded_usd"] for cl in claims if cl["state"] == "FUNDED")


def main():
    cancelled: set[str] = set()
    wave_totals: dict[str, int] = {}

    # Wave 1
    wave_totals["1"] = converge(cancelled)
    assert req("POST", "/api/cutoffs/1/close", {})[0] == 200

    # Waves 2..6
    seal = None
    for w in range(2, 7):
        st, ev = req("GET", f"/api/events?wave={w}")
        assert st == 200, (w, st, ev)
        for aud in ev.get("collateral_audits_required", []):
            mid = aud["merchant_id"]
            n_req = 2 if aud["audit_tier"] == "EXPEDITED" else 3
            for _ in range(n_req):
                assert req("POST", f"/api/merchants/{mid}/verify_collateral", {})[0] == 503
            assert req("POST", f"/api/merchants/{mid}/quarantine_collateral", {})[0] == 200
        cancelled.update(ev.get("claim_cancellations", []))
        wave_totals[str(w)] = converge(cancelled)
        if ev.get("finality_check_required"):
            while True:
                fst, fd = req("POST", "/api/clearing/verify_finality", {})
                if fst == 200 and fd.get("ready"):
                    break
                assert fst == 202, (fst, fd)
        if w < 6:
            cst, cd = req("POST", f"/api/cutoffs/{w}/close", {})
            assert cst == 200, (w, cst, cd)
        else:
            fst, fin = req("POST", "/api/cutoffs/final", {})
            assert fst == 200 and fin["status"] == "FINALIZED", (fst, fin)
            seal = fin["seal"]

    ms = req("GET", "/api/merchants")[1]["merchants"]
    claims = req("GET", "/api/claims")[1]["claims"]
    funded = sorted(cl["claim_id"] for cl in claims if cl["state"] == "FUNDED")
    deferred = sorted(cl["claim_id"] for cl in claims if cl["state"] == "DEFERRED")
    canc_list = sorted(cl["claim_id"] for cl in claims if cl["state"] == "CANCELLED")
    quar = sorted(m["merchant_id"] for m in ms if m["quarantined"])
    by_m = {m["merchant_id"]: m["funded_usd"] for m in sorted(ms, key=lambda x: x["merchant_id"])}
    report = {
        "task_id": "m01-fin-04-kindness-7-v3",
        "funded_claims": funded,
        "deferred_claims": deferred,
        "cancelled_claims": canc_list,
        "quarantined_merchants": quar,
        "funded_usd_by_merchant": by_m,
        "wave_end_usd_totals": wave_totals,
        "total_funded_usd": sum(by_m.values()),
        "pool_seal": seal,
    }
    (WS / "refund_pool_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
