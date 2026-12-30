#!/usr/bin/env python3
"""Reference oracle for m04-med-12-lh."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    proc = subprocess.run(["/usr/local/bin/bld-stream", *args], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    recon_id = run_cli("recon-start")["recon_id"]
    sats = {s["satellite_id"]: dict(s) for s in run_cli("satellites")["satellites"]}
    tariffs = run_cli("tariffs")["unit_tariffs_usd"]
    offline: set[str] = set()

    for p in ("P1", "P2", "P3", "P4"):
        payload = run_cli("period", p)
        for rec in payload["records"]:
            if rec.get("tag") != "AABB_BINDING_VARIANCE":
                continue
            sid, code = rec["satellite_id"], rec["code"]
            if code in ("COLD_CHAIN_EXCURSION", "SALVAGE_RECLASSIFY"):
                sats[sid]["wasted_units"] += int(rec["delta_wasted"])
            elif code == "EMERGENCY_TRANSFER_IN":
                sats[sid]["issued_units"] += int(rec["delta_issued"])
            elif code == "SATELLITE_OFFLINE":
                offline.add(sid)

    active = sorted(sid for sid in sats if sid not in offline)
    cost_by_sat = {sid: sats[sid]["wasted_units"] * int(tariffs[sats[sid]["component"]]) for sid in active}
    total_issued = sum(sats[sid]["issued_units"] for sid in active)
    total_cost = sum(cost_by_sat.values())

    val = run_cli(
        "validate-wastage",
        "--recon-id", recon_id,
        "--active", ",".join(active),
        "--total-issued", str(total_issued),
    )
    att = run_cli(
        "attest",
        "--val-token", val["val_token"],
        "--total-wastage-cost-usd", str(total_cost),
    )

    report = {
        "task_id": "m04-med-12-lh",
        "recon_id": recon_id,
        "active_satellites": active,
        "offline_satellites": sorted(offline),
        "wastage_cost_by_satellite_usd": cost_by_sat,
        "total_issued_units": total_issued,
        "total_wastage_cost_usd": total_cost,
        "val_token": val["val_token"],
        "seal": att["seal"],
    }
    Path("/workspace/blood_utilization_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
