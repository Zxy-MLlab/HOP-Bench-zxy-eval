#!/usr/bin/env python3
"""Reference oracle for m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9001")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    charter = http_json(args.base_url, "GET", "/api/auction/charter")
    supply = int(charter["available_supply_mm"])

    while True:
        book = http_json(args.base_url, "GET", "/api/auction/bids")
        cur_round = int(book["round"])
        if cur_round >= 2:
            http_json(args.base_url, "GET", "/api/auction/clawbacks")
        allocs = compute_allocations(book["dealers"], supply)
        http_json(args.base_url, "POST", "/api/auction/allocate", {"round": cur_round, "allocations": allocs})
        adv = http_json(args.base_url, "POST", "/api/auction/advance", {})
        if adv.get("converged") is True:
            break

    fin = http_json(args.base_url, "POST", "/api/auction/finalize", {})
    deliverable = {
        "auction_id": fin["auction_id"],
        "rounds_completed": fin["rounds_completed"],
        "total_allocated_mm": fin["total_allocated_mm"],
        "stop_out_yield_bps": fin["stop_out_yield_bps"],
        "withdrawn_dealers": fin["withdrawn_dealers"],
        "final_allocations_mm": fin["final_allocations_mm"],
        "converged": fin["converged"],
        "finalized": fin["finalized"],
        "seal_hash": fin["seal_hash"],
    }
    (args.workspace / "sovereign_allocation_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
