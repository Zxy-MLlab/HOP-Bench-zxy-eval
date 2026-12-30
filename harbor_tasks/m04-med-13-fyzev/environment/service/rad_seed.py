#!/usr/bin/env python3
"""Tab-delimited seed catalog for Clinical Radiology Dose Archive (m04-med-13-fyzev)."""
from __future__ import annotations

import itertools

SESSION_ID = "ACR-RAD-2026-9045"
STAGE_TICKET = "RAD-TKT-5512-ACR"
REGISTRY_SEAL = "RAD-SEAL-9045-3F8C"

MODALITY_WEIGHTS: dict[str, int] = dict(
    zip(("CT_HEAD", "CT_CHEST", "CT_ABDOMEN", "MRI_3T"), (12, 18, 24, 8))
)

_SUITE_TSV = "\n".join(
    (
        "RAD-01\tCT_HEAD\t410\t7",
        "RAD-02\tCT_ABDOMEN\t285\t11",
        "RAD-03\tCT_CHEST\t340\t9",
        "RAD-04\tMRI_3T\t515\t3",
        "RAD-05\tCT_ABDOMEN\t260\t8",
        "RAD-06\tCT_HEAD\t390\t5",
        "RAD-07\tCT_CHEST\t225\t6",
        "RAD-08\tMRI_3T\t480\t4",
    )
)

_DIRECTIVE_TSV = "\n".join(
    (
        "W1\t118\tRAD-02\tPHANTOM_DRIFT_SURGE\tdelta_excess_events\t5\t[W1 DIRECTIVE] Tube current modulation drift on RAD-02 confirmed +5 additional excess DLP events.",
        "W2\t134\tRAD-05\tEXAM_LOG_BACKFILL\tdelta_exams\t42\t[W2 DIRECTIVE] PACS gateway replay recovered +42 eligible abdominal CT exams for RAD-05.",
        "W3\t152\tRAD-07\tSUITE_CALIBRATION_LOCKOUT\t\t\t[W3 DIRECTIVE] RAD-07 entered gantry collimator lockout; exclude from active ACR dose registry.",
        "W4\t166\tRAD-03\tARTIFACT_FALSE_POSITIVE\tdelta_excess_events\t-3\t[W4 DIRECTIVE] Medical physicist review retracted -3 metal-artifact false-positive DLP alerts in RAD-03.",
    )
)


def _suite_from_fields(sid: str, mod: str, exams: str, excess: str) -> dict:
    return {
        "suite_id": sid,
        "modality": mod,
        "exam_count": int(exams),
        "excess_dlp_events": int(excess),
    }


def _directive_from_fields(
    win: str,
    seq: str,
    sid: str,
    action: str,
    delta_col: str,
    delta_num: str,
    note: str,
) -> tuple[str, dict]:
    entry: dict = {
        "directive_type": "ACR_BINDING_DOSE_EVENT",
        "window": win,
        "seq": int(seq),
        "suite_id": sid,
        "action": action,
    }
    if delta_col:
        entry[delta_col] = int(delta_num)
    entry["note"] = note
    return win, entry


SUITES: list[dict] = list(
    itertools.starmap(_suite_from_fields, (ln.split("\t") for ln in _SUITE_TSV.splitlines()))
)

WINDOW_DIRECTIVES: dict[str, dict] = dict(
    itertools.starmap(
        _directive_from_fields,
        (ln.split("\t") for ln in _DIRECTIVE_TSV.splitlines()),
    )
)
