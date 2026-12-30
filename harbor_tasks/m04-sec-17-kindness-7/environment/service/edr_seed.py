"""Seed catalog and window posture-drift directives for m04-sec-17-kindness-7."""
from __future__ import annotations

import csv
import io
import json

STALE_SENSOR_PENALTY = 20
POSTURE_SEAL = "EDR-ZTP-M04-17"

_FLEET_CSV = (
    "fleet_id,profile,drifted_hosts,risk_tier,stale_sensors\n"
    "FLT-01,eng-macos-corp,15,5,2\n"
    "FLT-02,fin-win11-locked,8,9,1\n"
    "FLT-03,ops-linux-bastion,10,8,0\n"
    "FLT-04,sales-laptop-roam,22,4,3\n"
    "FLT-05,kiosk-retail-pos,12,7,2\n"
    "FLT-06,contractor-vdi,17,6,4\n"
    "FLT-07,exec-mobile-mdm,6,10,1\n"
    "FLT-08,lab-build-runners,14,5,2\n"
)


def _decode_fleets(blob: str) -> list[dict]:
    parsed: list[dict] = []
    for row in csv.DictReader(io.StringIO(blob)):
        parsed.append(
            {
                "fleet_id": row["fleet_id"],
                "profile": row["profile"],
                "drifted_hosts": int(row["drifted_hosts"]),
                "risk_tier": int(row["risk_tier"]),
                "stale_sensors": int(row["stale_sensors"]),
            }
        )
    return parsed


_DIRECTIVE_JSON = """
{
  "W1": {
    "tag": "POSTURE_DRIFT_DIRECTIVE",
    "directive_id": "EDR-W1-312",
    "window": "W1",
    "fleet_id": "FLT-04",
    "action": "REMEDIATE_HOSTS",
    "delta_hosts": -6,
    "summary": "MDM auto-remediation brought 6 roaming sales laptops back into FileVault/firewall compliance."
  },
  "W2": {
    "tag": "POSTURE_DRIFT_DIRECTIVE",
    "directive_id": "EDR-W2-455",
    "window": "W2",
    "fleet_id": "FLT-01",
    "action": "SENSOR_HEARTBEAT_LOSS",
    "delta_stale": 3,
    "summary": "Three eng-macos-corp hosts missed >48h EDR kernel-extension heartbeats."
  },
  "W3": {
    "tag": "POSTURE_DRIFT_DIRECTIVE",
    "directive_id": "EDR-W3-608",
    "window": "W3",
    "fleet_id": "FLT-06",
    "action": "QUARANTINE_FLEET",
    "summary": "contractor-vdi pool isolated and offboarded pending VDI golden-image rebuild."
  },
  "W4": {
    "tag": "POSTURE_DRIFT_DIRECTIVE",
    "directive_id": "EDR-W4-789",
    "window": "W4",
    "fleet_id": "FLT-03",
    "action": "ESCALATE_TIER",
    "delta_tier": 2,
    "summary": "ops-linux-bastion escalated to Tier-10 privileged-access posture (+2 risk_tier)."
  }
}
"""

FLEETS: list[dict] = _decode_fleets(_FLEET_CSV)
DIRECTIVES: dict[str, dict] = json.loads(_DIRECTIVE_JSON)
