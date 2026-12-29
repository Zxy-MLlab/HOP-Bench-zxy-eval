#!/usr/bin/env python3
"""Seed data for Hospital Blood-Utilization & Wastage Streaming Audit (m04-med-12-lh)."""
from __future__ import annotations

RECON_ID = "BLD-RCN-2026-9044"
VAL_TOKEN = "BLD-VAL-6621-AABB"
ATTEST_SEAL = "BLD-SEAL-9044-3D9B"
UNIT_TARIFFS_USD = {"RBC": 240, "PLT": 520, "FFP": 95}

SATELLITES = [
    {"satellite_id": "BB-201", "campus": "Main-Trauma", "component": "RBC", "issued_units": 640, "wasted_units": 18},
    {"satellite_id": "BB-202", "campus": "Cardio-Tower", "component": "PLT", "issued_units": 210, "wasted_units": 11},
    {"satellite_id": "BB-203", "campus": "Oncology-West", "component": "PLT", "issued_units": 315, "wasted_units": 14},
    {"satellite_id": "BB-204", "campus": "East-Pavilion", "component": "RBC", "issued_units": 420, "wasted_units": 9},
    {"satellite_id": "BB-205", "campus": "Maternity-Center", "component": "FFP", "issued_units": 280, "wasted_units": 20},
    {"satellite_id": "BB-206", "campus": "North-Annex", "component": "FFP", "issued_units": 190, "wasted_units": 12},
    {"satellite_id": "BB-207", "campus": "Pediatric-Wing", "component": "RBC", "issued_units": 360, "wasted_units": 7},
    {"satellite_id": "BB-208", "campus": "Surgical-Annex", "component": "FFP", "issued_units": 250, "wasted_units": 16},
]

PERIOD_DIRECTIVES = {
    "P1": {
        "tag": "AABB_BINDING_VARIANCE",
        "period": "P1",
        "seq": 128,
        "satellite_id": "BB-202",
        "code": "COLD_CHAIN_EXCURSION",
        "delta_wasted": 14,
        "summary": "[P1 VARIANCE] Platelet agitator thermal excursion at BB-202 discarded +14 additional units.",
    },
    "P2": {
        "tag": "AABB_BINDING_VARIANCE",
        "period": "P2",
        "seq": 139,
        "satellite_id": "BB-204",
        "code": "EMERGENCY_TRANSFER_IN",
        "delta_issued": 80,
        "summary": "[P2 VARIANCE] Mass-casualty mutual aid transfer added +80 issued RBC units to BB-204.",
    },
    "P3": {
        "tag": "AABB_BINDING_VARIANCE",
        "period": "P3",
        "seq": 150,
        "satellite_id": "BB-206",
        "code": "SATELLITE_OFFLINE",
        "summary": "[P3 VARIANCE] BB-206 decommissioned during freezer replacement; exclude from active network audit.",
    },
    "P4": {
        "tag": "AABB_BINDING_VARIANCE",
        "period": "P4",
        "seq": 161,
        "satellite_id": "BB-208",
        "code": "SALVAGE_RECLASSIFY",
        "delta_wasted": -6,
        "summary": "[P4 VARIANCE] Thawed plasma salvaged for coagulation lab QC reduced BB-208 wasted_units by -6.",
    },
}
