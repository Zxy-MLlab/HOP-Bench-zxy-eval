#!/usr/bin/env python3
"""Reference oracle for m04-med-13-fyzev."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9045"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    session_id = api("POST", "/api/rad/session/open", {})["session_id"]
    suites = {s["suite_id"]: dict(s) for s in api("GET", "/api/rad/suites")["suites"]}
    weights = api("GET", "/api/rad/modality-limits")["weights"]
    locked_out: set[str] = set()

    for w in ("W1", "W2", "W3", "W4"):
        for rec in api("GET", f"/api/rad/windows/{w}")["records"]:
            if rec.get("directive_type") != "ACR_BINDING_DOSE_EVENT":
                continue
            sid, act = rec["suite_id"], rec["action"]
            if act in ("PHANTOM_DRIFT_SURGE", "ARTIFACT_FALSE_POSITIVE"):
                suites[sid]["excess_dlp_events"] += int(rec["delta_excess_events"])
            elif act == "EXAM_LOG_BACKFILL":
                suites[sid]["exam_count"] += int(rec["delta_exams"])
            elif act == "SUITE_CALIBRATION_LOCKOUT":
                locked_out.add(sid)

    active = sorted(sid for sid in suites if sid not in locked_out)
    risk_by_suite = {sid: suites[sid]["excess_dlp_events"] * int(weights[suites[sid]["modality"]]) for sid in active}
    total_exams = sum(suites[sid]["exam_count"] for sid in active)
    total_risk = sum(risk_by_suite.values())

    staged = api("POST", "/api/rad/stage", {
        "session_id": session_id,
        "active_suites": active,
        "total_exams": total_exams,
    })
    sealed = api("POST", "/api/rad/seal", {
        "stage_ticket": staged["stage_ticket"],
        "total_dose_risk_index": total_risk,
    })

    report = {
        "task_id": "m04-med-13-fyzev",
        "session_id": session_id,
        "active_suites": active,
        "locked_out_suites": sorted(locked_out),
        "dose_risk_index_by_suite": risk_by_suite,
        "total_exams": total_exams,
        "total_dose_risk_index": total_risk,
        "stage_ticket": staged["stage_ticket"],
        "registry_seal": sealed["registry_seal"],
    }
    Path("/workspace/radiology_dose_archive.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
