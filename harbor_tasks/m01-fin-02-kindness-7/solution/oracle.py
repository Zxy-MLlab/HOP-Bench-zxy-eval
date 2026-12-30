#!/usr/bin/env python3
"""Reference oracle for Mechanism-X upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse, json, urllib.error, urllib.request
from pathlib import Path


def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def compute_allocations(dealers: list[dict], supply_mm: int) -> dict[str, int]:
    ordered = sorted(dealers, key=lambda d: (int(d["yield_bps"]), d["dealer_id"]))
    rem = supply_mm
    allocs: dict[str, int] = {}
    for d in ordered:
        if d["status"] != "ACTIVE":
            allocs[d["dealer_id"]] = 0
            continue
        cap = min(int(d["bid_mm"]), int(d["credit_cap_mm"]))
        take = min(rem, cap)
        allocs[d["dealer_id"]] = take
        rem -= take
    return allocs


def process_stage_tickets(base_url: str, cur_round: int) -> None:
    _, tlist = http_json(base_url, "GET", "/api/auction/tickets")
    for tk in tlist["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        # Only process tickets eligible in current round (in Baseline without gates, TKT-R2-CBK returns 409 in round 1)
        if cur_round == 1 and tid == "TKT-R2-CBK":
            continue
        fails = 0
        started = False
        for _ in range(3):
            st, resp = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/process", {})
            if st == 200:
                started = True
                break
            if st == 503:
                fails += 1
                continue
            break
        if fails >= 3:
            st, _ = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/quarantine", {})
            assert st == 200
            continue
        if not started:
            continue
        while True:
            st, ev = http_json(base_url, "GET", f"/api/auction/tickets/{tid}/events")
            assert st == 200
            if ev.get("status") == "STALLED":
                rs, _ = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/reroute", {})
                assert rs == 200
                continue
            if ev.get("final") is True:
                break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9001")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    _, charter = http_json(args.base_url, "GET", "/api/auction/charter")
    supply = int(charter["available_supply_mm"])

    # Round 1 dealer clearance triage (no extra book read needed until after defer)
    _, book = http_json(args.base_url, "GET", "/api/auction/bids")
    for d in book["dealers"]:
        did = d["dealer_id"]
        st_c = None
        for _ in range(3):
            st, cr = http_json(args.base_url, "GET", f"/api/auction/dealers/{did}/clearance")
            assert st == 200
            st_c = cr["clearance_status"]
            if st_c == "CLEARED":
                break
        if st_c == "PENDING":
            st, _ = http_json(args.base_url, "POST", f"/api/auction/dealers/{did}/defer", {})
            assert st == 200

    while True:
        _, book = http_json(args.base_url, "GET", "/api/auction/bids")
        cur_round = int(book["round"])
        if cur_round >= 2:
            st, _ = http_json(args.base_url, "GET", "/api/auction/clawbacks")
            assert st == 200
        if cur_round in (1, 2, 4):
            process_stage_tickets(args.base_url, cur_round)
        allocs = compute_allocations(book["dealers"], supply)
        st, _ = http_json(args.base_url, "POST", "/api/auction/allocate", {"round": cur_round, "allocations": allocs})
        assert st == 200
        st, adv = http_json(args.base_url, "POST", "/api/auction/advance", {})
        assert st == 200
        if adv.get("provisional_close_ready") is True:
            st, prov = http_json(args.base_url, "POST", "/api/auction/finalize", {})
            assert st == 202 and prov.get("status") == "PROVISIONAL_CLOSE"
            continue
        if adv.get("converged") is True:
            break

    st, fin = http_json(args.base_url, "POST", "/api/auction/finalize", {})
    assert st == 200 and fin.get("status") == "FINAL_CLOSED"
    deliverable = {
        k: fin[k]
        for k in (
            "auction_id", "rounds_completed", "total_allocated_mm", "stop_out_yield_bps",
            "withdrawn_dealers", "deferred_dealers", "settled_tickets", "quarantined_tickets",
            "final_allocations_mm", "converged", "finalized", "seal_hash",
        )
    }
    (args.workspace / "sovereign_allocation_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
