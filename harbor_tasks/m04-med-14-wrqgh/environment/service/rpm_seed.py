#!/usr/bin/env python3
"""Seed data for Telehealth RPM Vital-Sign Escalation Streaming Audit (m04-med-14-wrqgh)."""
from __future__ import annotations

AUDIT_ID = "RPM-AUD-2026-9046"
STAGE_REF = "RPM-STG-6190-TELE"
ATTESTATION_CODE = "RPM-ATT-9046-8B2D"
TRIAGE_RATES_USD = {"HYPERTENSION": 45, "COPD_SPO2": 75, "DIABETES_CGM": 60}
SLA_POLICY = {"sla_bonus_per_cohort_usd": 250, "max_red_alerts_for_bonus": 10}

COHORTS = [
    {"cohort_id": "RPM-01", "pathway": "HYPERTENSION", "enrolled_patients": 190, "red_alerts": 8},
    {"cohort_id": "RPM-02", "pathway": "DIABETES_CGM", "enrolled_patients": 145, "red_alerts": 13},
    {"cohort_id": "RPM-03", "pathway": "COPD_SPO2", "enrolled_patients": 115, "red_alerts": 11},
    {"cohort_id": "RPM-04", "pathway": "HYPERTENSION", "enrolled_patients": 220, "red_alerts": 14},
    {"cohort_id": "RPM-05", "pathway": "COPD_SPO2", "enrolled_patients": 95, "red_alerts": 7},
    {"cohort_id": "RPM-06", "pathway": "DIABETES_CGM", "enrolled_patients": 160, "red_alerts": 12},
    {"cohort_id": "RPM-07", "pathway": "HYPERTENSION", "enrolled_patients": 205, "red_alerts": 9},
    {"cohort_id": "RPM-08", "pathway": "COPD_SPO2", "enrolled_patients": 130, "red_alerts": 15},
]

CYCLE_DIRECTIVES = {
    "S1": {
        "event_class": "RPM_BINDING_ESCALATION",
        "cycle": "S1",
        "seq": 122,
        "cohort_id": "RPM-03",
        "code": "SPO2_CLUSTER_SPIKE",
        "delta_alerts": 6,
        "note": "[S1 ESCALATION] Nocturnal SpO2 desaturation cluster verified +6 red alerts for RPM-03.",
    },
    "S2": {
        "event_class": "RPM_BINDING_ESCALATION",
        "cycle": "S2",
        "seq": 138,
        "cohort_id": "RPM-06",
        "code": "ENROLLMENT_SYNC_ADD",
        "delta_patients": 28,
        "note": "[S2 ESCALATION] EHR care-plan sync onboarded +28 continuous glucose patients to RPM-06.",
    },
    "S3": {
        "event_class": "RPM_BINDING_ESCALATION",
        "cycle": "S3",
        "seq": 151,
        "cohort_id": "RPM-08",
        "code": "GATEWAY_OUTAGE_PAUSE",
        "note": "[S3 ESCALATION] Cellular hub outage paused RPM-08; exclude from active escalation audit.",
    },
    "S4": {
        "event_class": "RPM_BINDING_ESCALATION",
        "cycle": "S4",
        "seq": 167,
        "cohort_id": "RPM-02",
        "code": "CUFF_ARTIFACT_DISMISS",
        "delta_alerts": -4,
        "note": "[S4 ESCALATION] Triage nurse review dismissed -4 sensor calibration false alerts in RPM-02.",
    },
}
