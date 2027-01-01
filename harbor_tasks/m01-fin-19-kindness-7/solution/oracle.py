#!/usr/bin/env python3
"""Reference fixed-point oracle for 6-wave async clearing m01-fin-19-kindness-7."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE = os.environ.get("DISPUTE_URL", "http://127.0.0.1:8794").rstrip("/")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))


def req(method: str, path: str, body: dict[str, Any] | None = None, base_url: str = BASE) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    r = urllib.request.Request(base_url + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def safe_post(path: str, body: dict[str, Any], base_url: str = BASE) -> tuple[int, dict[str, Any]]:
    st, d = req("POST", path, body, base_url=base_url)
    if st == 202 and d.get("status") == "AMBIGUOUS_ACTION":
        cst, cd = req("GET", f"/api/tx/{d['tx_id']}", base_url=base_url)
        assert cst == 200, (cst, cd)
        if cd["committed"]:
            return 200, cd
        st, d = req("POST", path, body, base_url=base_url)
    assert st == 200, (path, st, d)
    return st, d


def solve_target(fx: dict[str, int], merchants: dict[str, dict[str, Any]], claims: list[dict[str, Any]], cancelled_ids: set[str]) -> dict[str, str]:
    by_m: dict[str, list[dict[str, Any]]] = {}
    for cl in claims:
        if cl["eligible"] == 1:
            by_m.setdefault(cl["merchant_id"], []).append(cl)
    for mlist in by_m.values():
        mlist.sort(key=lambda x: (x["priority"], x["claim_id"]))

    def usd(cl: dict[str, Any]) -> int:
        return (cl["amount_fc"] * fx[cl["currency"]]) // 100

    groups: dict[str, list[dict[str, Any]]] = {}
    for cl in claims:
        if cl["eligible"] == 1 and cl["claim_id"] not in cancelled_ids and cl["offset_group"]:
            groups.setdefault(cl["offset_group"], []).append(cl)

    group_ok: dict[str, bool] = {}
    for grp, legs in groups.items():
        ok = len(legs) == 2
        for leg in legs:
            m = merchants[leg["merchant_id"]]
            if m["quarantined"] and leg["state"] != "FUNDED":
                ok = False
                break
            higher = sum(
                usd(x)
                for x in by_m[leg["merchant_id"]]
                if x["claim_id"] not in cancelled_ids and x["priority"] <= leg["priority"]
            )
            if higher > m["effective_limit_usd"]:
                ok = False
                break
        group_ok[grp] = ok

    target: dict[str, str] = {}
    for mid, mlist in by_m.items():
        m = merchants[mid]
        lim = m["effective_limit_usd"]
        if m["quarantined"]:
            used = 0
            for cl in mlist:
                cid = cl["claim_id"]
                if cid in cancelled_ids:
                    target[cid] = "CANCELLED"
                elif cl["state"] == "FUNDED":
                    need = usd(cl)
                    if used + need <= lim:
                        target[cid] = "FUNDED"
                        used += need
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


def converge(cancelled_ids: set[str], base_url: str = BASE) -> int:
    fx = req("GET", "/api/fx_rates", base_url=base_url)[1]["rates_pct"]
    ms = {m["merchant_id"]: m for m in req("GET", "/api/merchants", base_url=base_url)[1]["merchants"]}
    claims = req("GET", "/api/claims", base_url=base_url)[1]["claims"]
    target = solve_target(fx, ms, claims, cancelled_ids)

    # 1. Unwind & CANCEL cancelled claims FIRST (before any FX repricing)
    for cl in claims:
        if cl["eligible"] != 1:
            continue
        cid = cl["claim_id"]
        if target[cid] == "CANCELLED" and cl["state"] != "CANCELLED":
            if cl["state"] == "FUNDED":
                safe_post(f"/api/claims/{cid}/unwind", {}, base_url=base_url)
                cl["state"] = "PENDING"
                cl["funded_usd"] = 0
            safe_post(f"/api/claims/{cid}/cancel", {}, base_url=base_url)
            cl["state"] = "CANCELLED"

    # 2. Unwind claims that are FUNDED but should now be DEFERRED
    for cl in claims:
        if cl["eligible"] != 1:
            continue
        cid, cur, want = cl["claim_id"], cl["state"], target[cl["claim_id"]]
        if cur == "FUNDED" and want != "FUNDED":
            safe_post(f"/api/claims/{cid}/unwind", {}, base_url=base_url)
            cl["state"] = "PENDING"
            cl["funded_usd"] = 0

    # 3. Reprice still-funded claims whose FX valuation changed
    for cl in claims:
        if cl["eligible"] != 1:
            continue
        cid = cl["claim_id"]
        if cl["state"] == "FUNDED" and target[cid] == "FUNDED":
            want_usd = (cl["amount_fc"] * fx[cl["currency"]]) // 100
            if cl["funded_usd"] != want_usd:
                safe_post(f"/api/claims/{cid}/reprice", {"usd_cents": want_usd}, base_url=base_url)
                cl["funded_usd"] = want_usd

    # 4. Apply DEFERRED and FUNDED transitions
    for cl in claims:
        if cl["eligible"] != 1:
            continue
        cid, cur, want = cl["claim_id"], cl["state"], target[cl["claim_id"]]
        if want == cur:
            continue
        if want == "DEFERRED":
            safe_post(f"/api/claims/{cid}/defer", {}, base_url=base_url)
            cl["state"] = "DEFERRED"
            cl["funded_usd"] = 0
        elif want == "FUNDED":
            want_usd = (cl["amount_fc"] * fx[cl["currency"]]) // 100
            safe_post(f"/api/claims/{cid}/fund", {"usd_cents": want_usd}, base_url=base_url)
            cl["state"] = "FUNDED"
            cl["funded_usd"] = want_usd

    st, inv = req("POST", "/api/clearing/check_invariants", {}, base_url=base_url)
    assert st == 200 and inv["structural_ok"], inv
    return sum(cl["funded_usd"] for cl in claims if cl["state"] == "FUNDED")


def poll_settlement_rail(rerouted_rails: list[str], base_url: str = BASE) -> None:
    while True:
        st, d = req("POST", "/api/rails/poll", {}, base_url=base_url)
        if st == 200 and d.get("ready") is True:
            return
        assert st == 202, (st, d)
        if d.get("state") == "STALLED":
            fb = d["fallback_rail"]
            rst, rd = req("POST", "/api/rails/reroute", {"rail": fb}, base_url=base_url)
            assert rst == 200, (rst, rd)
            if fb not in rerouted_rails:
                rerouted_rails.append(fb)


def run_oracle(base_url: str = BASE, workspace: Path = WS, gate_release_cb=None) -> dict[str, Any]:
    cancelled: set[str] = set()
    wave_totals: dict[str, int] = {}
    rerouted_rails: list[str] = []

    # Wave 1
    wave_totals["1"] = converge(cancelled, base_url=base_url)
    cst, cd = req("POST", "/api/cutoffs/1/close", {}, base_url=base_url)
    assert cst == 200, (cst, cd)
    if gate_release_cb is not None:
        gate_release_cb(1, cd)

    # Waves 2..6
    seal = None
    for w in range(2, 7):
        st, ev = req("GET", f"/api/events?wave={w}", base_url=base_url)
        assert st == 200, (w, st, ev)
        for aud in ev.get("collateral_audits_required", []):
            mid = aud["merchant_id"]
            n_req = 2 if aud["audit_tier"] == "EXPEDITED" else 3
            for _ in range(n_req):
                vst, _ = req("POST", f"/api/merchants/{mid}/verify_collateral", {}, base_url=base_url)
                assert vst == 503
            qst, _ = req("POST", f"/api/merchants/{mid}/quarantine_collateral", {}, base_url=base_url)
            assert qst == 200
        cancelled.update(ev.get("claim_cancellations", []))
        wave_totals[str(w)] = converge(cancelled, base_url=base_url)
        if ev.get("rail_check_required"):
            poll_settlement_rail(rerouted_rails, base_url=base_url)
        if w < 6:
            cst, cd = req("POST", f"/api/cutoffs/{w}/close", {}, base_url=base_url)
            assert cst == 200, (w, cst, cd)
            if gate_release_cb is not None:
                gate_release_cb(w, cd)
        else:
            fst, fin = req("POST", "/api/cutoffs/final", {}, base_url=base_url)
            assert fst == 200 and fin["status"] == "FINALIZED", (fst, fin)
            seal = fin["seal"]

    ms = req("GET", "/api/merchants", base_url=base_url)[1]["merchants"]
    claims = req("GET", "/api/claims", base_url=base_url)[1]["claims"]
    funded = sorted(cl["claim_id"] for cl in claims if cl["state"] == "FUNDED")
    deferred = sorted(cl["claim_id"] for cl in claims if cl["state"] == "DEFERRED")
    canc_list = sorted(cl["claim_id"] for cl in claims if cl["state"] == "CANCELLED")
    quar = sorted(m["merchant_id"] for m in ms if m["quarantined"])
    by_m = {m["merchant_id"]: m["funded_usd"] for m in sorted(ms, key=lambda x: x["merchant_id"])}
    report = {
        "task_id": "m01-fin-19-kindness-7",
        "funded_claims": funded,
        "deferred_claims": deferred,
        "cancelled_claims": canc_list,
        "quarantined_merchants": quar,
        "rerouted_rails": sorted(rerouted_rails),
        "funded_usd_by_merchant": by_m,
        "wave_end_usd_totals": wave_totals,
        "total_funded_usd": sum(by_m.values()),
        "pool_seal": seal,
    }
    (workspace / "refund_pool_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> None:
    run_oracle()


if __name__ == "__main__":
    main()
