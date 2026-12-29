#!/usr/bin/env python3
"""Seed data for Multi-Site Dialysis Water-Quality Telemetry Streaming Audit (m04-med-10-dhtaaa123)."""
from __future__ import annotations

SESSION_ID = "DIAL-SES-2026-9042"
COMPLIANCE_TICKET = "DIAL-CHK-7714-AAMI"
AUDIT_SEAL = "DIAL-SEAL-9042-8C2F"
ACTION_LEVEL_MILLI_EU = 250

CENTERS = [
    {"center_id": "DC-101", "region": "Midwest-North", "stations": 22, "endotoxin_milli_eu": 115},
    {"center_id": "DC-102", "region": "Midwest-South", "stations": 18, "endotoxin_milli_eu": 180},
    {"center_id": "DC-103", "region": "Northeast-Bay", "stations": 26, "endotoxin_milli_eu": 140},
    {"center_id": "DC-104", "region": "Pacific-Metro", "stations": 20, "endotoxin_milli_eu": 125},
    {"center_id": "DC-105", "region": "Southeast-Core", "stations": 24, "endotoxin_milli_eu": 210},
    {"center_id": "DC-106", "region": "Southwest-Mesa", "stations": 16, "endotoxin_milli_eu": 265},
    {"center_id": "DC-107", "region": "Mountain-West", "stations": 19, "endotoxin_milli_eu": 195},
    {"center_id": "DC-108", "region": "Atlantic-Piedmont", "stations": 28, "endotoxin_milli_eu": 130},
]

QUARTER_DIRECTIVES = {
    "Q1": {
        "record_type": "BINDING_WATER_DIRECTIVE",
        "quarter": "Q1",
        "seq": 131,
        "center_id": "DC-102",
        "directive": "RO_MEMBRANE_DRIFT",
        "delta_milli_eu": 95,
        "detail": "[Q1 BINDING] Secondary RO loop fouling at DC-102 raised endotoxin baseline by +95 mEU/mL.",
    },
    "Q2": {
        "record_type": "BINDING_WATER_DIRECTIVE",
        "quarter": "Q2",
        "seq": 142,
        "center_id": "DC-104",
        "directive": "STATION_EXPANSION",
        "delta_stations": 6,
        "detail": "[Q2 BINDING] DC-104 commissioned +6 additional hemodialysis stations on loop B.",
    },
    "Q3": {
        "record_type": "BINDING_WATER_DIRECTIVE",
        "quarter": "Q3",
        "seq": 153,
        "center_id": "DC-107",
        "directive": "WATER_LOOP_QUARANTINE",
        "detail": "[Q3 BINDING] DC-107 central water distribution loop quarantined for biofilm remediation; exclude from active fleet.",
    },
    "Q4": {
        "record_type": "BINDING_WATER_DIRECTIVE",
        "quarter": "Q4",
        "seq": 164,
        "center_id": "DC-105",
        "directive": "DISINFECTION_RESET",
        "delta_milli_eu": -40,
        "detail": "[Q4 BINDING] Peracetic acid heat-disinfection cycle at DC-105 reduced endotoxin baseline by -40 mEU/mL.",
    },
}
