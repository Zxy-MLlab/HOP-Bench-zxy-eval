#!/usr/bin/env python3
"""Reference oracle for m04-med-05-fyzev."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    out = subprocess.check_output(["bio-stream", *args], text=True)
    return json.loads(out)


def main() -> None:
    freezers = {f["freezer_id"]: dict(f) for f in run_cli("freezers")["freezers"]}
    risk = run_cli("stability")["risk_unit_per_min"]
    pol = run_cli("policy")
    condemned: set[str] = set()

    for w in ("W1", "W2", "W3", "W4"):
        for rec in run_cli("window", w)["records"]:
            if rec.get("record_type") != "COLDCHAIN_DEVIATION_EVENT":
                continue
            fid, code = rec["freezer_id"], rec["event_code"]
            if code in ("LN2_VALVE_DRIFT", "SENSOR_RECALIBRATION"):
                freezers[fid]["excursion_minutes"] += int(rec["delta_excursion_min"])
            elif code == "ALIQUOT_TRANSFER":
                freezers[fid]["stored_aliquots"] += int(rec["delta_aliquots"])
            elif code == "UNIT_CONDEMNED":
                condemned.add(fid)

    viable = sorted(fid for fid in freezers if fid not in condemned)
    deg = {}
    for fid in viable:
        f = freezers[fid]
        idx = (f["stored_aliquots"] * f["excursion_minutes"] * risk[f["specimen_type"]]) // 10
        if f["excursion_minutes"] >= pol["critical_excursion_min"]:
            idx += pol["thermal_shock_penalty_units"]
        deg[fid] = idx

    total = sum(deg.values())
    cert = run_cli("certify", "--viable-freezers", ",".join(viable), "--total-degradation-index", str(total))

    report = {
        "task_id": "m04-med-05-fyzev",
        "viable_freezers": viable,
        "condemned_freezers": sorted(condemned),
        "degradation_by_freezer": deg,
        "total_degradation_index": total,
        "seal": cert["seal"],
    }
    Path("/workspace/biobank_coldchain_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
