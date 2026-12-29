#!/usr/bin/env python3
"""Seed data for Heart-Failure Telemetry Readmission-Risk Streaming Ledger (m04-med-hf01)."""
from __future__ import annotations

LEDGER_ID = "HF-LDG-2026-9047"
STAGE_KEY = "HF-STG-7821-CARD"
LEDGER_SEAL = "HF-SEAL-9047-4E9A"
RISK_MULTIPLIERS = {"NYHA_II": 14, "NYHA_III": 22, "NYHA_IV": 35}
CLINIC_PENALTY_CAP = 600

CLINICS = [
    {"clinic_id": "HF-01", "nyha_focus": "NYHA_II", "discharges": 260, "readmissions_30d": 12},
    {"clinic_id": "HF-02", "nyha_focus": "NYHA_IV", "discharges": 175, "readmissions_30d": 14},
    {"clinic_id": "HF-03", "nyha_focus": "NYHA_III", "discharges": 210, "readmissions_30d": 16},
    {"clinic_id": "HF-04", "nyha_focus": "NYHA_II", "discharges": 290, "readmissions_30d": 10},
    {"clinic_id": "HF-05", "nyha_focus": "NYHA_IV", "discharges": 155, "readmissions_30d": 18},
    {"clinic_id": "HF-06", "nyha_focus": "NYHA_III", "discharges": 195, "readmissions_30d": 11},
    {"clinic_id": "HF-07", "nyha_focus": "NYHA_III", "discharges": 230, "readmissions_30d": 15},
    {"clinic_id": "HF-08", "nyha_focus": "NYHA_II", "discharges": 310, "readmissions_30d": 9},
]

QUARTER_DIRECTIVES = {
    "Q1": {
        "marker": "HF_BINDING_RECONCILIATION",
        "quarter": "Q1",
        "seq": 119,
        "clinic_id": "HF-02",
        "action": "LATE_ED_READMISSION",
        "delta_readmissions": 5,
        "note": "[Q1 RECONCILIATION] Out-of-network ED claims linkage confirmed +5 30-day readmissions for HF-02.",
    },
    "Q2": {
        "marker": "HF_BINDING_RECONCILIATION",
        "quarter": "Q2",
        "seq": 135,
        "clinic_id": "HF-04",
        "action": "DISCHARGE_CENSUS_AUDIT",
        "delta_discharges": 30,
        "note": "[Q2 RECONCILIATION] Inpatient cardiology census audit added +30 eligible index discharges to HF-04.",
    },
    "Q3": {
        "marker": "HF_BINDING_RECONCILIATION",
        "quarter": "Q3",
        "seq": 149,
        "clinic_id": "HF-06",
        "action": "CLINIC_MERGER_DEACTIVATE",
        "note": "[Q3 RECONCILIATION] HF-06 consolidated into regional heart institute; exclude from active ledger.",
    },
    "Q4": {
        "marker": "HF_BINDING_RECONCILIATION",
        "quarter": "Q4",
        "seq": 164,
        "clinic_id": "HF-07",
        "action": "PLANNED_ABLATION_EXEMPT",
        "delta_readmissions": -3,
        "note": "[Q4 RECONCILIATION] HRRP clinical chart review exempted -3 planned catheter ablations in HF-07.",
    },
}
