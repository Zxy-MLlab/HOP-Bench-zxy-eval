"""Seed data and period overrides for m04-sec-12-lh."""
from __future__ import annotations

EXEMPT_ENDPOINT_FACTOR = 12

UNITS = [
    {
        "unit_id": "BU-01",
        "division": "WealthMgmt",
        "active_channels": 8,
        "sensitivity_score": 9,
        "exempt_endpoints": 5
    },
    {
        "unit_id": "BU-02",
        "division": "RetailCards",
        "active_channels": 10,
        "sensitivity_score": 7,
        "exempt_endpoints": 4
    },
    {
        "unit_id": "BU-03",
        "division": "ClinicalOps",
        "active_channels": 6,
        "sensitivity_score": 10,
        "exempt_endpoints": 3
    },
    {
        "unit_id": "BU-04",
        "division": "TreasuryDesk",
        "active_channels": 7,
        "sensitivity_score": 8,
        "exempt_endpoints": 9
    },
    {
        "unit_id": "BU-05",
        "division": "SupplyOps",
        "active_channels": 9,
        "sensitivity_score": 5,
        "exempt_endpoints": 6
    },
    {
        "unit_id": "BU-06",
        "division": "CustomerCare",
        "active_channels": 11,
        "sensitivity_score": 4,
        "exempt_endpoints": 7
    },
    {
        "unit_id": "BU-07",
        "division": "MAndADivest",
        "active_channels": 14,
        "sensitivity_score": 6,
        "exempt_endpoints": 8
    },
    {
        "unit_id": "BU-08",
        "division": "RnDCore",
        "active_channels": 8,
        "sensitivity_score": 7,
        "exempt_endpoints": 2
    }
]

OVERRIDES = {
    "P1": {
        "tag": "DLP_POLICY_OVERRIDE",
        "override_id": "DLP-OVR-P1-155",
        "period": "P1",
        "unit_id": "BU-02",
        "action": "ADD_CHANNEL",
        "delta_channels": 3,
        "memo": "RetailCards onboarded 3 partner SFTP egress channels into DLP inspection scope.",
    },
    "P2": {
        "tag": "DLP_POLICY_OVERRIDE",
        "override_id": "DLP-OVR-P2-284",
        "period": "P2",
        "unit_id": "BU-04",
        "action": "REVOKE_EXEMPTION",
        "delta_exempt": -4,
        "memo": "TreasuryDesk revoked 4 legacy terminal DLP exemptions after agent upgrade.",
    },
    "P3": {
        "tag": "DLP_POLICY_OVERRIDE",
        "override_id": "DLP-OVR-P3-468",
        "period": "P3",
        "unit_id": "BU-07",
        "action": "UNIT_DIVESTED",
        "memo": "MAndADivest unit carved out and excluded from corporate exfiltration exposure.",
    },
    "P4": {
        "tag": "DLP_POLICY_OVERRIDE",
        "override_id": "DLP-OVR-P4-731",
        "period": "P4",
        "unit_id": "BU-08",
        "action": "UPGRADE_SENSITIVITY",
        "delta_sensitivity": 4,
        "memo": "RnDCore proprietary silicon schematics elevated sensitivity_score by +4.",
    },
}

DLP_SEAL = "DLP-REC-M04-12"
