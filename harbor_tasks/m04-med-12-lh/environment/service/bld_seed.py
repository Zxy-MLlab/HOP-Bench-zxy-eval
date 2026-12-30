#!/usr/bin/env python3
"""Namedtuple-backed seed definitions for Blood-Utilization Audit (m04-med-12-lh)."""
from __future__ import annotations

from collections import namedtuple

RECON_ID = "BLD-RCN-2026-9044"
VAL_TOKEN = "BLD-VAL-6621-AABB"
ATTEST_SEAL = "BLD-SEAL-9044-3D9B"
UNIT_TARIFFS_USD = dict([("RBC", 240), ("PLT", 520), ("FFP", 95)])

_SatRow = namedtuple("_SatRow", "satellite_id campus component issued_units wasted_units")

_RAW_SATS = [
    _SatRow("BB-201", "Main-Trauma", "RBC", 640, 18),
    _SatRow("BB-202", "Cardio-Tower", "PLT", 210, 11),
    _SatRow("BB-203", "Oncology-West", "PLT", 315, 14),
    _SatRow("BB-204", "East-Pavilion", "RBC", 420, 9),
    _SatRow("BB-205", "Maternity-Center", "FFP", 280, 20),
    _SatRow("BB-206", "North-Annex", "FFP", 190, 12),
    _SatRow("BB-207", "Pediatric-Wing", "RBC", 360, 7),
    _SatRow("BB-208", "Surgical-Annex", "FFP", 250, 16),
]

SATELLITES: list[dict] = [item._asdict() for item in _RAW_SATS]

_VarRow = namedtuple("_VarRow", "period seq satellite_id code delta_field delta_value summary")

_RAW_VARIANCES = [
    _VarRow(
        "P1",
        128,
        "BB-202",
        "COLD_CHAIN_EXCURSION",
        "delta_wasted",
        14,
        "[P1 VARIANCE] Platelet agitator thermal excursion at BB-202 discarded +14 additional units.",
    ),
    _VarRow(
        "P2",
        139,
        "BB-204",
        "EMERGENCY_TRANSFER_IN",
        "delta_issued",
        80,
        "[P2 VARIANCE] Mass-casualty mutual aid transfer added +80 issued RBC units to BB-204.",
    ),
    _VarRow(
        "P3",
        150,
        "BB-206",
        "SATELLITE_OFFLINE",
        None,
        None,
        "[P3 VARIANCE] BB-206 decommissioned during freezer replacement; exclude from active network audit.",
    ),
    _VarRow(
        "P4",
        161,
        "BB-208",
        "SALVAGE_RECLASSIFY",
        "delta_wasted",
        -6,
        "[P4 VARIANCE] Thawed plasma salvaged for coagulation lab QC reduced BB-208 wasted_units by -6.",
    ),
]


def _build_variance_map() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in _RAW_VARIANCES:
        rec: dict = {
            "tag": "AABB_BINDING_VARIANCE",
            "period": row.period,
            "seq": row.seq,
            "satellite_id": row.satellite_id,
            "code": row.code,
        }
        if row.delta_field is not None:
            rec[row.delta_field] = row.delta_value
        rec["summary"] = row.summary
        out[row.period] = rec
    return out


PERIOD_DIRECTIVES: dict[str, dict] = _build_variance_map()
