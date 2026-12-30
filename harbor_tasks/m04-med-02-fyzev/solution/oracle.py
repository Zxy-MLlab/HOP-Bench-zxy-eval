#!/usr/bin/env python3
"""Reference oracle for m04-med-02-fyzev."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8966"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def main() -> None:
    cohorts = {c["cohort_id"]: dict(c) for c in api("GET", "/api/trial/cohorts")["cohorts"]}
    halted: set[str] = set()
    for q in ("Q1", "Q2", "Q3", "Q4"):
        for rec in api("GET", f"/api/trial/stream/{q}")["records"]:
            if rec.get("tag") != "BINDING_PROTOCOL":
                continue
            cid, rule = rec["cohort_id"], rec["rule"]
            if rule == "DOSE_REDUCE":
                cohorts[cid]["dose_mg"] += int(rec["delta_mg"])
            elif rule == "ENROLL_EXPAND":
                cohorts[cid]["patients"] += int(rec["delta_patients"])
            elif rule == "SAE_HALT":
                halted.add(cid)

    active = sorted(cid for cid in cohorts if cid not in halted)
    exposure = {cid: cohorts[cid]["patients"] * cohorts[cid]["dose_mg"] for cid in active}
    total = sum(exposure.values())
    att = api("POST", "/api/trial/attest", {"active_cohorts": active, "total_exposure_mg": total})

    report = {
        "task_id": "m04-med-02-fyzev",
        "active_cohorts": active,
        "halted_cohorts": sorted(halted),
        "exposure_by_cohort": exposure,
        "total_exposure_mg": total,
        "seal": att["seal"],
    }
    Path("/workspace/oncology_exposure_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
