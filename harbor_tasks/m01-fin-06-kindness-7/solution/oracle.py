#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("FX_URL", "http://127.0.0.1:8790").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "fx_closing_report.json"

def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())

def run_oracle(reverse_order: bool = False):
    st, brs = req("GET", "/api/branches"); assert st == 200
    bnames = [b["branch"] for b in brs["branches"]]
    if reverse_order: bnames.reverse()
    sealed = {}
    for b in bnames:
        cur = 0; winners = {}; boundary = 0
        while True:
            s, p = req("GET", f"/api/branches/{b}/feed?cursor={cur}"); assert s == 200
            for it in p["items"]:
                tid = it["tx_id"]
                if tid not in winners or it["rev"] > winners[tid]["rev"]: winners[tid] = it
            boundary = cur
            if p["watermark"] >= 100 and p["pending"] == 0: break
            cur = p["next_cursor"]
        tot = sum((it["amount_fc"] * it["rate_pct"]) // 100 for it in winners.values() if not it["cancelled"])
        assert req("POST", f"/api/branches/{b}/seal", {"boundary_cursor": boundary, "total_cents": tot})[0] == 200
        sealed[b] = tot
    adjusted = dict(sealed)
    s, corrs = req("GET", "/api/corrections"); assert s == 200
    quarantined, offsets, tickets = [], [], []
    for c in corrs["corrections"]:
        cid = c["corr_id"]
        if c["net_delta_cents"] == 0:
            pos = sum(x["delta_cents"] for x in c["legs"] if x["delta_cents"] > 0)
            assert req("POST", f"/api/corrections/{cid}/offset", {"matched_principal_cents": pos})[0] == 200
            offsets.append(cid)
        fails = 0
        while True:
            sp, pr = req("POST", f"/api/corrections/{cid}/present", {"net_delta_cents": c["net_delta_cents"]})
            if sp == 200:
                tickets.append((pr["ticket_id"], c["branch"])); break
            fails += 1
            if fails >= 3:
                assert req("POST", f"/api/corrections/{cid}/quarantine", {"reason": "persistent_503"})[0] == 200
                quarantined.append(cid); break
    for tid, b in tickets:
        cur = 0
        while True:
            se, evp = req("GET", f"/api/tickets/{tid}/events?cursor={cur}"); assert se == 200
            for e in evp["events"]:
                if e["state"] == "posted": adjusted[b] += int(e["delta_cents"])
            if evp["final"]: break
            cur = evp["next_cursor"]
    sc, cr = req("POST", "/api/clearing/close", {}); assert sc == 200
    if cr.get("reopen_required"):
        _, corrs2 = req("GET", "/api/corrections")
        for c in corrs2["corrections"]:
            if c["status"] == "OPEN":
                sp, pr = req("POST", f"/api/corrections/{c['corr_id']}/present", {"net_delta_cents": c["net_delta_cents"]}); assert sp == 200
                tid = pr["ticket_id"]; tickets.append((tid, c["branch"]))
                cur = 0
                while True:
                    se, evp = req("GET", f"/api/tickets/{tid}/events?cursor={cur}"); assert se == 200
                    for e in evp["events"]:
                        if e["state"] == "posted": adjusted[c["branch"]] += int(e["delta_cents"])
                    if evp["final"]: break
                    cur = evp["next_cursor"]
        sc2, cr2 = req("POST", "/api/clearing/close", {}); assert sc2 == 200 and cr2["status"] == "FINAL_CLOSED"
    REP.write_text(json.dumps({
        "sealed_totals_cents": dict(sorted(sealed.items())),
        "adjusted_totals_cents": dict(sorted(adjusted.items())),
        "quarantined_corrections": sorted(quarantined),
        "offset_corrections": sorted(offsets),
        "settled_tickets": sorted(t for t, _ in tickets),
    }, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    run_oracle()
