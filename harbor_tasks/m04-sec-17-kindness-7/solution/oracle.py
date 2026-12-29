#!/usr/bin/env python3
"""Reference oracle for m04-sec-17-kindness-7."""
from __future__ import annotations
import json
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9057"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    fleets = {f["fleet_id"]: dict(f) for f in api("GET", "/api/edr/fleets")["fleets"]}
    weights = api("GET", "/api/edr/weights")
    spen = int(weights["stale_sensor_penalty"])
    quarantined: set[str] = set()

    for wid in ("W1", "W2", "W3", "W4"):
        did = ""
        for hb in api("GET", f"/api/edr/window/{wid}")["heartbeats"]:
            if hb.get("tag") != "POSTURE_DRIFT_DIRECTIVE":
                continue
            did = hb["directive_id"]
            fid, act = hb["fleet_id"], hb["action"]
            if act == "REMEDIATE_HOSTS":
                fleets[fid]["drifted_hosts"] += int(hb["delta_hosts"])
            elif act == "SENSOR_HEARTBEAT_LOSS":
                fleets[fid]["stale_sensors"] += int(hb["delta_stale"])
            elif act == "ESCALATE_TIER":
                fleets[fid]["risk_tier"] += int(hb["delta_tier"])
            elif act == "QUARANTINE_FLEET":
                quarantined.add(fid)
        api("POST", f"/api/edr/record/{wid}", {"directive_id": did})

    active = sorted(fid for fid in fleets if fid not in quarantined)
    drift = {
        fid: fleets[fid]["drifted_hosts"] * fleets[fid]["risk_tier"] + fleets[fid]["stale_sensors"] * spen
        for fid in active
    }
    total = sum(drift.values())
    api("POST", "/api/edr/reconcile", {
        "active_fleets": active,
        "quarantined_fleets": sorted(quarantined),
        "total_drift_index": total,
    })
    sig = api("POST", "/api/edr/sign", {"total_drift_index": total})
    out = {
        "task_id": "m04-sec-17-kindness-7",
        "active_fleets": active,
        "quarantined_fleets": sorted(quarantined),
        "drift_index_by_fleet": drift,
        "total_drift_index": total,
        "posture_seal": sig["posture_seal"],
    }
    Path("/workspace/edr_posture_reconciliation.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
