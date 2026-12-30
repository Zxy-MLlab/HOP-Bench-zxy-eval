#!/usr/bin/env python3
"""Reference oracle for m04-ops-02-wrqgh."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def cli(*args: str) -> dict:
    proc = subprocess.run(["k8s-stream", *args], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    audit_id = cli("start-audit")["audit_id"]
    pools = {p["pool_id"]: dict(p) for p in cli("pools")["pools"]}
    spot_rates = cli("spot-rates")["spot_rates_cents"]
    region_mults = cli("region-multipliers")["region_multipliers_pct"]
    decommissioned: set[str] = set()

    for w in ("W1", "W2", "W3", "W4"):
        for rec in cli("window", w)["records"]:
            if rec.get("tag") != "FINOPS_BINDING_ADJUSTMENT":
                continue
            pid, act = rec["pool_id"], rec["action"]
            if act in ("GPU_SURGE_BACKFILL", "SPOT_CREDIT_REBATE"):
                pools[pid]["node_hours"] += int(rec["delta_node_hours"])
            elif act == "HPA_THRASH_RECOUNT":
                pools[pid]["autoscale_events"] += int(rec["delta_autoscale_events"])
            elif act == "CLUSTER_DECOMMISSIONED":
                decommissioned.add(pid)

    active = sorted(pid for pid in pools if pid not in decommissioned)
    cost_by_pool = {
        pid: (
            pools[pid]["node_hours"]
            * int(spot_rates[pools[pid]["instance_class"]])
            * int(region_mults[pools[pid]["region"]])
        ) // 100
        for pid in active
    }
    total_events = sum(pools[pid]["autoscale_events"] for pid in active)
    total_cost = sum(cost_by_pool.values())

    staged = cli(
        "stage-cost",
        "--audit-id", audit_id,
        "--active", ",".join(active),
        "--total-autoscale-events", str(total_events),
    )
    signed = cli(
        "sign-audit",
        "--stage-token", staged["stage_token"],
        "--total-cost-cents", str(total_cost),
    )

    report = {
        "task_id": "m04-ops-02-wrqgh",
        "audit_id": audit_id,
        "active_pools": active,
        "decommissioned_pools": sorted(decommissioned),
        "cost_cents_by_pool": cost_by_pool,
        "total_autoscale_events": total_events,
        "total_cost_cents": total_cost,
        "stage_token": staged["stage_token"],
        "finops_seal": signed["finops_seal"],
    }
    Path("/workspace/k8s_autoscale_cost_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
