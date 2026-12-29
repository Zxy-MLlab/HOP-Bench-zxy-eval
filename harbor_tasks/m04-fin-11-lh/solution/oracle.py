#!/usr/bin/env python3
"""Reference oracle for m04-fin-11-lh."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9034"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    pools = {p["pool_id"]: dict(p) for p in api("GET", "/api/sl/pools")["pools"]}
    suspended: set[str] = set()

    for c in ("C1", "C2", "C3", "C4"):
        for rec in api("GET", f"/api/sl/cycles/{c}")["records"]:
            if rec.get("marker") != "PB_BINDING_RERATE":
                continue
            pid, kind = rec["pool_id"], rec["kind"]
            if kind in ("SPECIAL_RERATE", "REBATE_BUMP"):
                pools[pid]["rebate_bps"] += int(rec["delta_bps"])
            elif kind == "COLLATERAL_RECALL":
                pools[pid]["collateral_m"] += int(rec["delta_collateral_m"])
            elif kind == "POOL_SUSPEND":
                suspended.add(pid)

    active = sorted(pid for pid in pools if pid not in suspended)
    rebates = {pid: pools[pid]["collateral_m"] * pools[pid]["rebate_bps"] * 25 for pid in active}
    total = sum(rebates.values())

    staged = api("POST", "/api/sl/stage", {"active_pools": active, "rebate_by_pool": rebates})
    fin = api("POST", "/api/sl/finalize", {"stage_token": staged["stage_token"], "total_rebate_usd": total})

    report = {
        "task_id": "m04-fin-11-lh",
        "active_pools": active,
        "suspended_pools": sorted(suspended),
        "rebate_by_pool_usd": rebates,
        "total_rebate_usd": total,
        "stage_token": staged["stage_token"],
        "seal": fin["seal"],
    }
    Path("/workspace/stock_loan_rebates.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
