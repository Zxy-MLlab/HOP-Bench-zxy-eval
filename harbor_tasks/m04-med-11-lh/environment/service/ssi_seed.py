#!/usr/bin/env python3
"""Seed data for Surgical Site Infection (SSI) Surveillance Streaming Ledger (m04-med-11-lh)."""
from __future__ import annotations

WINDOW_ID = "NHSN-WIN-2026-9043"
STAGE_TOKEN = "SSI-STG-4418-NHSN"
FILING_SEAL = "SSI-SEAL-9043-7A1E"
RISK_WEIGHTS = {"LOW": 10, "MOD": 15, "HIGH": 25}

DEPARTMENTS = [
    {"dept_id": "SURG-01", "specialty": "Orthopedic-Joint", "procedures": 320, "observed_ssi": 6, "risk_tier": "MOD"},
    {"dept_id": "SURG-02", "specialty": "Colorectal", "procedures": 210, "observed_ssi": 9, "risk_tier": "HIGH"},
    {"dept_id": "SURG-03", "specialty": "Cardiothoracic", "procedures": 185, "observed_ssi": 8, "risk_tier": "HIGH"},
    {"dept_id": "SURG-04", "specialty": "Vascular", "procedures": 240, "observed_ssi": 5, "risk_tier": "MOD"},
    {"dept_id": "SURG-05", "specialty": "General-Trauma", "procedures": 410, "observed_ssi": 11, "risk_tier": "MOD"},
    {"dept_id": "SURG-06", "specialty": "Ophthalmic", "procedures": 520, "observed_ssi": 2, "risk_tier": "LOW"},
    {"dept_id": "SURG-07", "specialty": "Neurosurgery", "procedures": 150, "observed_ssi": 4, "risk_tier": "HIGH"},
    {"dept_id": "SURG-08", "specialty": "Urology", "procedures": 295, "observed_ssi": 4, "risk_tier": "LOW"},
]

COHORT_DIRECTIVES = {
    "C1": {
        "flag": "NHSN_BINDING_ADJUDICATION",
        "cohort": "C1",
        "seq": 124,
        "dept_id": "SURG-02",
        "action": "LATE_CULTURE_CONFIRMED",
        "delta_ssi": 4,
        "note": "[C1 ADJUDICATION] Deep incisional microbiology cultures confirmed +4 additional SSI cases in SURG-02.",
    },
    "C2": {
        "flag": "NHSN_BINDING_ADJUDICATION",
        "cohort": "C2",
        "seq": 136,
        "dept_id": "SURG-05",
        "action": "CASE_VOLUME_REVISED",
        "delta_procedures": 35,
        "note": "[C2 ADJUDICATION] Emergency OR log reconciliation added +35 eligible procedures to SURG-05.",
    },
    "C3": {
        "flag": "NHSN_BINDING_ADJUDICATION",
        "cohort": "C3",
        "seq": 148,
        "dept_id": "SURG-07",
        "action": "WARD_DIVERSION_SUSPEND",
        "note": "[C3 ADJUDICATION] SURG-07 placed on HVAC wing renovation diversion; exclude from active NHSN rollup.",
    },
    "C4": {
        "flag": "NHSN_BINDING_ADJUDICATION",
        "cohort": "C4",
        "seq": 160,
        "dept_id": "SURG-03",
        "action": "DUPLICATE_CASE_RETRACT",
        "delta_ssi": -2,
        "note": "[C4 ADJUDICATION] Infection preventionist deduplication retracted -2 duplicate SSI entries in SURG-03.",
    },
}
