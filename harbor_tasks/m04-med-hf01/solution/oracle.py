#!/usr/bin/env python3
"""Reference oracle for m04-med-hf01."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9047"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    ledger_id = api("POST", "/api/hf/ledger/open", {})["ledger_id"]
    clinics = {c["clinic_id"]: dict(c) for c in api("GET", "/api/hf/clinics")["clinics"]}
    mults = api("GET", "/api/hf/risk-multipliers")["multipliers"]
    cap = int(api("GET", "/api/hf/benchmark-cap")["clinic_penalty_cap"])
    deactivated: set[str] = set()

    for q in ("Q1", "Q2", "Q3", "Q4"):
        for rec in api("GET", f"/api/hf/quarters/{q}")["records"]:
            if rec.get("marker") != "HF_BINDING_RECONCILIATION":
                continue
            cid, act = rec["clinic_id"], rec["action"]
            if act in ("LATE_ED_READMISSION", "PLANNED_ABLATION_EXEMPT"):
                clinics[cid]["readmissions_30d"] += int(rec["delta_readmissions"])
            elif act == "DISCHARGE_CENSUS_AUDIT":
                clinics[cid]["discharges"] += int(rec["delta_discharges"])
            elif act == "CLINIC_MERGER_DEACTIVATE":
                deactivated.add(cid)

    active = sorted(cid for cid in clinics if cid not in deactivated)
    capped_by_clinic = {
        cid: min(clinics[cid]["readmissions_30d"] * int(mults[clinics[cid]["nyha_focus"]]), cap)
        for cid in active
    }
    total_discharges = sum(clinics[cid]["discharges"] for cid in active)
    total_penalty = sum(capped_by_clinic.values())

    staged = api("POST", "/api/hf/stage", {
        "ledger_id": ledger_id,
        "active_clinics": active,
        "total_discharges": total_discharges,
    })
    committed = api("POST", "/api/hf/commit", {
        "stage_key": staged["stage_key"],
        "total_capped_penalty": total_penalty,
    })

    report = {
        "task_id": "m04-med-hf01",
        "ledger_id": ledger_id,
        "active_clinics": active,
        "deactivated_clinics": sorted(deactivated),
        "capped_penalty_by_clinic": capped_by_clinic,
        "total_discharges": total_discharges,
        "total_capped_penalty": total_penalty,
        "stage_key": staged["stage_key"],
        "ledger_seal": committed["ledger_seal"],
    }
    Path("/workspace/hf_readmission_ledger.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
