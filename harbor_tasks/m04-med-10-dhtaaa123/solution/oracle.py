#!/usr/bin/env python3
"""Reference oracle for m04-med-10-dhtaaa123."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    proc = subprocess.run(["/usr/local/bin/dial-stream", *args], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    session_id = run_cli("session-open")["session_id"]
    centers = {c["center_id"]: dict(c) for c in run_cli("centers")["centers"]}
    action_level = int(run_cli("standards")["action_level_milli_eu"])
    quarantined: set[str] = set()

    for q in ("Q1", "Q2", "Q3", "Q4"):
        payload = run_cli("quarter", q)
        for rec in payload["records"]:
            if rec.get("record_type") != "BINDING_WATER_DIRECTIVE":
                continue
            cid, d = rec["center_id"], rec["directive"]
            if d in ("RO_MEMBRANE_DRIFT", "DISINFECTION_RESET"):
                centers[cid]["endotoxin_milli_eu"] += int(rec["delta_milli_eu"])
            elif d == "STATION_EXPANSION":
                centers[cid]["stations"] += int(rec["delta_stations"])
            elif d == "WATER_LOOP_QUARANTINE":
                quarantined.add(cid)

    active = sorted(cid for cid in centers if cid not in quarantined)
    exceedances = sorted(cid for cid in active if centers[cid]["endotoxin_milli_eu"] >= action_level)
    load_by_center = {cid: centers[cid]["stations"] * centers[cid]["endotoxin_milli_eu"] for cid in active}
    total_load = sum(load_by_center.values())

    chk = run_cli(
        "check-compliance",
        "--session-id", session_id,
        "--active", ",".join(active),
        "--exceedances", ",".join(exceedances),
        "--total-load", str(total_load),
    )
    sealed = run_cli("seal-audit", "--ticket", chk["ticket"], "--total-load", str(total_load))

    report = {
        "task_id": "m04-med-10-dhtaaa123",
        "session_id": session_id,
        "active_centers": active,
        "quarantined_centers": sorted(quarantined),
        "exceedance_centers": exceedances,
        "compliance_load_by_center": load_by_center,
        "total_compliance_load": total_load,
        "ticket": chk["ticket"],
        "seal": sealed["seal"],
    }
    Path("/workspace/dialysis_water_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
