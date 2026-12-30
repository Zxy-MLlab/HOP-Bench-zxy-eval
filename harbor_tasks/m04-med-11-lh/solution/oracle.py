#!/usr/bin/env python3
"""Reference oracle for m04-med-11-lh."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9043"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    window_id = api("POST", "/api/ssi/window/open", {})["window_id"]
    depts = {d["dept_id"]: dict(d) for d in api("GET", "/api/ssi/departments")["departments"]}
    weights = api("GET", "/api/ssi/risk-weights")["weights"]
    suspended: set[str] = set()

    for c in ("C1", "C2", "C3", "C4"):
        for rec in api("GET", f"/api/ssi/cohorts/{c}")["records"]:
            if rec.get("flag") != "NHSN_BINDING_ADJUDICATION":
                continue
            did, act = rec["dept_id"], rec["action"]
            if act in ("LATE_CULTURE_CONFIRMED", "DUPLICATE_CASE_RETRACT"):
                depts[did]["observed_ssi"] += int(rec["delta_ssi"])
            elif act == "CASE_VOLUME_REVISED":
                depts[did]["procedures"] += int(rec["delta_procedures"])
            elif act == "WARD_DIVERSION_SUSPEND":
                suspended.add(did)

    active = sorted(did for did in depts if did not in suspended)
    burden_by_dept = {did: depts[did]["observed_ssi"] * int(weights[depts[did]["risk_tier"]]) for did in active}
    total_procs = sum(depts[did]["procedures"] for did in active)
    total_burden = sum(burden_by_dept.values())

    staged = api("POST", "/api/ssi/stage", {
        "window_id": window_id,
        "active_departments": active,
        "total_procedures": total_procs,
    })
    committed = api("POST", "/api/ssi/commit", {
        "stage_token": staged["stage_token"],
        "total_weighted_burden": total_burden,
    })

    report = {
        "task_id": "m04-med-11-lh",
        "window_id": window_id,
        "active_departments": active,
        "suspended_departments": sorted(suspended),
        "weighted_burden_by_dept": burden_by_dept,
        "total_procedures": total_procs,
        "total_weighted_burden": total_burden,
        "stage_token": staged["stage_token"],
        "seal": committed["seal"],
    }
    Path("/workspace/ssi_surveillance_ledger.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
