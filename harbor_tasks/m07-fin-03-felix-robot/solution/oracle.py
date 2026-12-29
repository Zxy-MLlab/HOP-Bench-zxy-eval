#!/usr/bin/env python3
"""Reference oracle for m07-fin-03-felix-robot."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8989")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    trades = call(args.base_url, "GET", "/api/repo/trades")["trades"]
    prices = call(args.base_url, "GET", "/api/repo/collateral/prices")["prices_usd"]
    haircuts = call(args.base_url, "GET", "/api/repo/haircuts")["haircuts"]
    elig = call(args.base_url, "GET", "/api/repo/eligibility")

    elig_classes = set(elig["eligible_asset_classes"])
    restricted_cps = set(elig["restricted_counterparties"])

    allocations = []
    excluded = {}
    for t in trades:
        tid = t["trade_id"]
        if t["counterparty"] in restricted_cps:
            excluded[tid] = "RESTRICTED_COUNTERPARTY"
            continue
        if t["collateral_asset_class"] not in elig_classes:
            excluded[tid] = "INELIGIBLE_ASSET_CLASS"
            continue
        interest = round(t["cash_principal_usd"] * (t["repo_rate_bps"] / 10000.0) * (t["term_days"] / 360.0), 2)
        req_cov = round(t["cash_principal_usd"] + interest, 2)
        adj_val = round(t["collateral_qty"] * prices[t["collateral_cusip"]] * (1.0 - haircuts[t["collateral_asset_class"]]), 2)
        if adj_val < req_cov:
            excluded[tid] = "COLLATERAL_DEFICIT"
            continue
        allocations.append({"trade_id": tid, "haircut_adjusted_value_usd": adj_val})

    call(args.base_url, "POST", "/api/repo/allocate", {"allocations": allocations, "excluded_trades": excluded})
    st = call(args.base_url, "GET", "/api/repo/clearing/status")
    assert st["ready_for_readback"] is True

    rb1 = call(args.base_url, "GET", "/api/repo/clearing/readback")
    amended = []
    for entry in rb1["entries"]:
        if entry["status"] != "MATCHED":
            call(
                args.base_url,
                "POST",
                "/api/repo/allocate/amend",
                {
                    "trade_id": entry["trade_id"],
                    "haircut_adjusted_value_usd": entry["expected_adjusted_value_usd"],
                    "reason": "STALE_HAIRCUT_ECHO",
                },
            )
            amended.append(entry["trade_id"])

    rb2 = call(args.base_url, "GET", "/api/repo/clearing/readback")
    assert rb2["all_matched"] is True and rb2["mismatch_count"] == 0

    seal = call(args.base_url, "POST", "/api/repo/seal", {})
    deliverable = {
        "task_id": "m07-fin-03-felix-robot",
        "eligible_trades": sorted(a["trade_id"] for a in allocations),
        "excluded_trades": {k: excluded[k] for k in sorted(excluded)},
        "amended_trades": sorted(amended),
        "verified_total_collateral_usd": seal["verified_total_collateral_usd"],
        "readback_verified": seal["readback_verified"],
        "attestation_seal": seal["attestation_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "repo_collateral_attestation.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
