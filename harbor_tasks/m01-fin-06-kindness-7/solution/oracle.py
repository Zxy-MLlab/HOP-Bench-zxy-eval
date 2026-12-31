#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("FX_URL", "http://127.0.0.1:8790").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "fx_closing_report.json"
SLA_MAX = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def run_oracle(reverse_order: bool = False):
    st, brs = req("GET", "/api/branches")
    assert st == 200
    bnames = [b["branch"] for b in brs["branches"]]
    if reverse_order:
        bnames.reverse()
    sealed = {}
    win_by_branch = {}
    for b in bnames:
        cur = 0
        winners = {}
        boundary = 0
        while True:
            s, p = req("GET", f"/api/branches/{b}/feed?cursor={cur}")
            assert s == 200
            for it in p["items"]:
                tid = it["tx_id"]
                if tid not in winners or it["rev"] > winners[tid]["rev"]:
                    winners[tid] = it
            boundary = cur
            if p["watermark"] >= 100 and p["pending"] == 0:
                break
            cur = p["next_cursor"]
        tot = sum((it["amount_fc"] * it["rate_pct"]) // 100 for it in winners.values() if not it["cancelled"])
        assert req("POST", f"/api/branches/{b}/seal", {"boundary_cursor": boundary, "total_cents": tot})[0] == 200
        sealed[b] = tot
        win_by_branch[b] = winners

    adjusted = dict(sealed)
    wave_net = {}
    quarantined, offsets, tickets, superseded = [], [], [], {}

    while True:
        s, data = req("GET", "/api/corrections")
        assert s == 200, (s, data)
        cur_w = str(data["current_wave"])
        wave_net.setdefault(cur_w, 0)
        new_tickets = []
        for c in data["corrections"]:
            if c.get("status") != "OPEN":
                continue
            cid = c["corr_id"]
            net_d = sum(int(x["delta_cents"]) for x in c["legs"])
            if net_d == 0 and not c.get("offset_done"):
                pos = sum(x["delta_cents"] for x in c["legs"] if x["delta_cents"] > 0)
                assert req("POST", f"/api/corrections/{cid}/offset", {"matched_principal_cents": pos})[0] == 200
                offsets.append(cid)
            max_503 = SLA_MAX[c["sla_class"]]
            fails_503 = 0
            while True:
                sp, pr = req("POST", f"/api/corrections/{cid}/present", {"net_delta_cents": net_d})
                if sp == 200:
                    new_tickets.append((pr["ticket_id"], c["branch"]))
                    tickets.append(pr["ticket_id"])
                    break
                if sp == 202 and pr.get("status") == "AMBIGUOUS_COMMIT":
                    stx, txr = req("GET", f"/api/corrections/{cid}/tx_status")
                    assert stx == 200
                    if txr["committed"]:
                        new_tickets.append((txr["ticket_id"], c["branch"]))
                        tickets.append(txr["ticket_id"])
                        break
                    continue
                if sp == 202 and pr.get("status") == "PENDING_SETTLEMENT":
                    continue
                if sp == 503:
                    fails_503 += 1
                    if fails_503 >= max_503:
                        assert req("POST", f"/api/corrections/{cid}/quarantine", {"reason": "sla_503_exhausted"})[0] == 200
                        quarantined.append(cid)
                        break
                else:
                    raise RuntimeError(f"Unexpected {sp}: {pr}")
        for tid, b in new_tickets:
            cur = 0
            while True:
                se, evp = req("GET", f"/api/tickets/{tid}/events?cursor={cur}")
                assert se == 200
                for e in evp["events"]:
                    if e["state"] == "posted":
                        d = int(e["delta_cents"])
                        adjusted[b] += d
                        wave_net[cur_w] += d
                        if e.get("supersedes_ticket"):
                            superseded[e["supersedes_ticket"]] = tid
                if evp["final"]:
                    break
                cur = evp["next_cursor"]
        for am in data.get("branch_rate_amendments") or []:
            br, tx_id, new_r = am["branch"], am["tx_id"], int(am["new_rate_pct"])
            it = win_by_branch[br][tx_id]
            old_c = (it["amount_fc"] * it["rate_pct"]) // 100
            new_c = (it["amount_fc"] * new_r) // 100
            delta = new_c - old_c
            assert req("POST", f"/api/branches/{br}/revalue", {"tx_id": tx_id, "delta_cents": delta})[0] == 200
            it["rate_pct"] = new_r
            adjusted[br] += delta
            wave_net[cur_w] += delta
        sc, cr = req("POST", "/api/clearing/close", {})
        assert sc == 200, (sc, cr)
        if cr.get("status") == "FINAL_CLOSED" and not cr.get("reopen_required"):
            break

    REP.write_text(json.dumps({
        "sealed_totals_cents": dict(sorted(sealed.items())),
        "adjusted_totals_cents": dict(sorted(adjusted.items())),
        "wave_net_deltas_cents": dict(sorted(wave_net.items())),
        "quarantined_corrections": sorted(quarantined),
        "offset_corrections": sorted(offsets),
        "settled_tickets": sorted(tickets),
        "superseded_tickets": dict(sorted(superseded.items())),
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
