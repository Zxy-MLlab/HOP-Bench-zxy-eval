"""Seed data and window posture-drift directives for m04-sec-17-kindness-7."""
from __future__ import annotations

STALE_SENSOR_PENALTY = 20

FLEETS = [
    {"fleet_id": "FLT-01", "profile": "eng-macos-corp", "drifted_hosts": 15, "risk_tier": 5, "stale_sensors": 2},
    {"fleet_id": "FLT-02", "profile": "fin-win11-locked", "drifted_hosts": 8, "risk_tier": 9, "stale_sensors": 1},
    {"fleet_id": "FLT-03", "profile": "ops-linux-bastion", "drifted_hosts": 10, "risk_tier": 8, "stale_sensors": 0},
    {"fleet_id": "FLT-04", "profile": "sales-laptop-roam", "drifted_hosts": 22, "risk_tier": 4, "stale_sensors": 3},
    {"fleet_id": "FLT-05", "profile": "kiosk-retail-pos", "drifted_hosts": 12, "risk_tier": 7, "stale_sensors": 2},
    {"fleet_id": "FLT-06", "profile": "contractor-vdi", "drifted_hosts": 17, "risk_tier": 6, "stale_sensors": 4},
    {"fleet_id": "FLT-07", "profile": "exec-mobile-mdm", "drifted_hosts": 6, "risk_tier": 10, "stale_sensors": 1},
    {"fleet_id": "FLT-08", "profile": "lab-build-runners", "drifted_hosts": 14, "risk_tier": 5, "stale_sensors": 2},
]

DIRECTIVES = {
    "W1": {
        "tag": "POSTURE_DRIFT_DIRECTIVE",
        "directive_id": "EDR-W1-312",
        "window": "W1",
        "fleet_id": "FLT-04",
        "action": "REMEDIATE_HOSTS",
        "delta_hosts": -6,
        "summary": "MDM auto-remediation brought 6 roaming sales laptops back into FileVault/firewall compliance.",
    },
    "W2": {
        "tag": "POSTURE_DRIFT_DIRECTIVE",
        "directive_id": "EDR-W2-455",
        "window": "W2",
        "fleet_id": "FLT-01",
        "action": "SENSOR_HEARTBEAT_LOSS",
        "delta_stale": 3,
        "summary": "Three eng-macos-corp hosts missed >48h EDR kernel-extension heartbeats.",
    },
    "W3": {
        "tag": "POSTURE_DRIFT_DIRECTIVE",
        "directive_id": "EDR-W3-608",
        "window": "W3",
        "fleet_id": "FLT-06",
        "action": "QUARANTINE_FLEET",
        "summary": "contractor-vdi pool isolated and offboarded pending VDI golden-image rebuild.",
    },
    "W4": {
        "tag": "POSTURE_DRIFT_DIRECTIVE",
        "directive_id": "EDR-W4-789",
        "window": "W4",
        "fleet_id": "FLT-03",
        "action": "ESCALATE_TIER",
        "delta_tier": 2,
        "summary": "ops-linux-bastion escalated to Tier-10 privileged-access posture (+2 risk_tier).",
    },
}

POSTURE_SEAL = "EDR-ZTP-M04-17"
