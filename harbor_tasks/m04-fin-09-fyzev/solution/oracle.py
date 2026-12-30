#!/usr/bin/env python3
"""Reference oracle for m04-fin-09-fyzev."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9032"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    desks = {d["desk_id"]: dict(d) for d in api("GET", "/api/fx/desks")["desks"]}
    policy = api("GET", "/api/fx/policy")
    frozen: set[str] = set()

    for q in ("Q1", "Q2", "Q3", "Q4"):
        for rec in api("GET", f"/api/fx/stream/{q}")["records"]:
            if rec.get("event_class") != "BINDING_TREASURY_DIRECTIVE":
                continue
            did, act = rec["desk_id"], rec["action"]
            if act == "SPREAD_REPRICE":
                desks[did]["rollover_bps"] += int(rec["delta_bps"])
            elif act in ("NOTIONAL_TRIM", "NOTIONAL_EXPAND"):
                desks[did]["notional_m"] += int(rec["delta_notional_m"])
            elif act == "DESK_FREEZE":
                frozen.add(did)

    active = sorted(did for did in desks if did not in frozen)
    costs = {}
    for did in active:
        d = desks[did]
        c = d["notional_m"] * d["rollover_bps"] * policy["basis_multiplier_usd"]
        if d["notional_m"] >= policy["surcharge_threshold_m"]:
            c += policy["liquidity_surcharge_usd"]
        costs[did] = c
    total = sum(costs.values())
    att = api("POST", "/api/fx/attest", {"active_desks": active, "total_rollover_cost_usd": total})

    report = {
        "task_id": "m04-fin-09-fyzev",
        "active_desks": active,
        "frozen_desks": sorted(frozen),
        "cost_by_desk_usd": costs,
        "total_rollover_cost_usd": total,
        "seal": att["seal"],
    }
    Path("/workspace/fx_swap_rollover_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
