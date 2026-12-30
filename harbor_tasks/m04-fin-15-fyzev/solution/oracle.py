#!/usr/bin/env python3
"""Reference oracle for m04-fin-15-fyzev."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9037"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    tranches = {t["tranche_id"]: dict(t) for t in api("GET", "/api/syndicate/tranches")["tranches"]}
    sched = api("GET", "/api/syndicate/fee-schedule")
    cb = api("GET", "/api/syndicate/clawback-rules")
    withdrawn: set[str] = set()
    clawbacks: set[str] = set()

    for q in ("Q1", "Q2", "Q3", "Q4"):
        for rec in api("GET", f"/api/syndicate/stream/{q}")["records"]:
            if rec.get("event_class") != "SYNDICATE_FEE_DIRECTIVE":
                continue
            tid, act = rec["tranche_id"], rec["action"]
            if act == "FEE_STEP_UP":
                tranches[tid]["arrangement_bps"] += int(rec["delta_bps"])
            elif act == "COMMITMENT_UPSIZE":
                tranches[tid]["commitment_m"] += int(rec["delta_commitment_m"])
            elif act == "TRANCHE_WITHDRAWN":
                withdrawn.add(tid)
            elif act == "CLAWBACK_ASSESSMENT":
                clawbacks.add(tid)

    active = sorted(tid for tid in tranches if tid not in withdrawn)
    fees = {}
    for tid in active:
        t = tranches[tid]
        gross = t["commitment_m"] * t["arrangement_bps"] * sched["bps_multiplier_usd"]
        if t["commitment_m"] >= sched["rebate_threshold_m"]:
            gross -= sched["underwriting_rebate_usd"]
        lead = (gross * t["lead_share_pct"]) // 100
        if tid in clawbacks:
            lead = (lead * (100 - cb["clawback_rate_pct"])) // 100
        fees[tid] = lead

    total = sum(fees.values())
    res = api("POST", "/api/syndicate/settle", {"active_tranches": active, "total_lead_fee_usd": total})

    report = {
        "task_id": "m04-fin-15-fyzev",
        "active_tranches": active,
        "withdrawn_tranches": sorted(withdrawn),
        "clawback_tranches": sorted(clawbacks),
        "lead_fee_by_tranche_usd": fees,
        "total_lead_fee_usd": total,
        "seal": res["seal"],
    }
    Path("/workspace/syndicate_fee_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
