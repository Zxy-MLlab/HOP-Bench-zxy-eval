#!/usr/bin/env python3
"""Seed data for Clinical Radiology Radiation-Dose Registry Streaming Archive (m04-med-13-fyzev)."""
from __future__ import annotations

SESSION_ID = "ACR-RAD-2026-9045"
STAGE_TICKET = "RAD-TKT-5512-ACR"
REGISTRY_SEAL = "RAD-SEAL-9045-3F8C"
MODALITY_WEIGHTS = {"CT_HEAD": 12, "CT_CHEST": 18, "CT_ABDOMEN": 24, "MRI_3T": 8}

SUITES = [
    {"suite_id": "RAD-01", "modality": "CT_HEAD", "exam_count": 410, "excess_dlp_events": 7},
    {"suite_id": "RAD-02", "modality": "CT_ABDOMEN", "exam_count": 285, "excess_dlp_events": 11},
    {"suite_id": "RAD-03", "modality": "CT_CHEST", "exam_count": 340, "excess_dlp_events": 9},
    {"suite_id": "RAD-04", "modality": "MRI_3T", "exam_count": 515, "excess_dlp_events": 3},
    {"suite_id": "RAD-05", "modality": "CT_ABDOMEN", "exam_count": 260, "excess_dlp_events": 8},
    {"suite_id": "RAD-06", "modality": "CT_HEAD", "exam_count": 390, "excess_dlp_events": 5},
    {"suite_id": "RAD-07", "modality": "CT_CHEST", "exam_count": 225, "excess_dlp_events": 6},
    {"suite_id": "RAD-08", "modality": "MRI_3T", "exam_count": 480, "excess_dlp_events": 4},
]

WINDOW_DIRECTIVES = {
    "W1": {
        "directive_type": "ACR_BINDING_DOSE_EVENT",
        "window": "W1",
        "seq": 118,
        "suite_id": "RAD-02",
        "action": "PHANTOM_DRIFT_SURGE",
        "delta_excess_events": 5,
        "note": "[W1 DIRECTIVE] Tube current modulation drift on RAD-02 confirmed +5 additional excess DLP events.",
    },
    "W2": {
        "directive_type": "ACR_BINDING_DOSE_EVENT",
        "window": "W2",
        "seq": 134,
        "suite_id": "RAD-05",
        "action": "EXAM_LOG_BACKFILL",
        "delta_exams": 42,
        "note": "[W2 DIRECTIVE] PACS gateway replay recovered +42 eligible abdominal CT exams for RAD-05.",
    },
    "W3": {
        "directive_type": "ACR_BINDING_DOSE_EVENT",
        "window": "W3",
        "seq": 152,
        "suite_id": "RAD-07",
        "action": "SUITE_CALIBRATION_LOCKOUT",
        "note": "[W3 DIRECTIVE] RAD-07 entered gantry collimator lockout; exclude from active ACR dose registry.",
    },
    "W4": {
        "directive_type": "ACR_BINDING_DOSE_EVENT",
        "window": "W4",
        "seq": 166,
        "suite_id": "RAD-03",
        "action": "ARTIFACT_FALSE_POSITIVE",
        "delta_excess_events": -3,
        "note": "[W4 DIRECTIVE] Medical physicist review retracted -3 metal-artifact false-positive DLP alerts in RAD-03.",
    },
}
