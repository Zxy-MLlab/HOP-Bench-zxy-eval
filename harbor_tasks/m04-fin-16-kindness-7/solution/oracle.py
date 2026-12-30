#!/usr/bin/env python3
"""Reference oracle for m04-fin-16-kindness-7."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    out = subprocess.check_output(["whr-stream", *args], text=True)
    return json.loads(out)


def main() -> None:
    lots = {x["lot_id"]: dict(x) for x in run_cli("lots")["lots"]}
    tariffs = run_cli("tariffs")["daily_cents_per_ton"]
    rules = run_cli("grade-rules")
    cancelled: set[str] = set()

    for m in ("M1", "M2", "M3", "M4"):
        for rec in run_cli("stream", m)["records"]:
            if rec.get("record_type") != "WAREHOUSE_CUSTODY_DIRECTIVE":
                continue
            lid, d = rec["lot_id"], rec["directive"]
            if d == "PARTIAL_LOADOUT":
                lots[lid]["metric_tons"] += int(rec["delta_tons"])
            elif d == "GRADE_DOWNGRADE":
                lots[lid]["grade_tier"] = rec["new_grade"]
            elif d == "WARRANT_CANCELLED":
                cancelled.add(lid)
            elif d == "STORAGE_EXTEND":
                lots[lid]["storage_days"] += int(rec["delta_days"])

    active = sorted(lid for lid in lots if lid not in cancelled)
    accruals = {}
    for lid in active:
        x = lots[lid]
        usd = (x["metric_tons"] * x["storage_days"] * tariffs[x["metal"]]) // 100
        if x["metric_tons"] >= rules["bulk_discount_tons"]:
            usd -= rules["bulk_discount_usd"]
        if x["grade_tier"] == "OFF_GRADE":
            usd += rules["off_grade_surcharge_usd"]
        accruals[lid] = usd

    total = sum(accruals.values())
    fin = run_cli("finalize", "--active-lots", ",".join(active), "--total-accrual-usd", str(total))

    report = {
        "task_id": "m04-fin-16-kindness-7",
        "active_lots": active,
        "cancelled_lots": sorted(cancelled),
        "accrual_usd_by_lot": accruals,
        "total_accrual_usd": total,
        "seal": fin["seal"],
    }
    Path("/workspace/whr_storage_accrual.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
