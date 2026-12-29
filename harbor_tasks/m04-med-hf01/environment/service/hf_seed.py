#!/usr/bin/env python3
"""Seed fixtures for Heart-Failure Readmission-Risk Streaming Ledger (m04-med-hf01)."""
from __future__ import annotations

import configparser

LEDGER_ID = "HF-LDG-2026-9047"
STAGE_KEY = "HF-STG-7821-CARD"
LEDGER_SEAL = "HF-SEAL-9047-4E9A"
CLINIC_PENALTY_CAP = 600
RISK_MULTIPLIERS = dict(NYHA_II=14, NYHA_III=22, NYHA_IV=35)

_CLINIC_INI = """
[HF-01]
nyha_focus = NYHA_II
discharges = 260
readmissions_30d = 12

[HF-02]
nyha_focus = NYHA_IV
discharges = 175
readmissions_30d = 14

[HF-03]
nyha_focus = NYHA_III
discharges = 210
readmissions_30d = 16

[HF-04]
nyha_focus = NYHA_II
discharges = 290
readmissions_30d = 10

[HF-05]
nyha_focus = NYHA_IV
discharges = 155
readmissions_30d = 18

[HF-06]
nyha_focus = NYHA_III
discharges = 195
readmissions_30d = 11

[HF-07]
nyha_focus = NYHA_III
discharges = 230
readmissions_30d = 15

[HF-08]
nyha_focus = NYHA_II
discharges = 310
readmissions_30d = 9
"""

_DIRECTIVE_INI = """
[Q1]
seq = 119
clinic_id = HF-02
action = LATE_ED_READMISSION
delta_key = delta_readmissions
delta_val = 5
note = [Q1 RECONCILIATION] Out-of-network ED claims linkage confirmed +5 30-day readmissions for HF-02.

[Q2]
seq = 135
clinic_id = HF-04
action = DISCHARGE_CENSUS_AUDIT
delta_key = delta_discharges
delta_val = 30
note = [Q2 RECONCILIATION] Inpatient cardiology census audit added +30 eligible index discharges to HF-04.

[Q3]
seq = 149
clinic_id = HF-06
action = CLINIC_MERGER_DEACTIVATE
note = [Q3 RECONCILIATION] HF-06 consolidated into regional heart institute; exclude from active ledger.

[Q4]
seq = 164
clinic_id = HF-07
action = PLANNED_ABLATION_EXEMPT
delta_key = delta_readmissions
delta_val = -3
note = [Q4 RECONCILIATION] HRRP clinical chart review exempted -3 planned catheter ablations in HF-07.
"""


def _load_clinics() -> list[dict]:
    parser = configparser.ConfigParser()
    parser.read_string(_CLINIC_INI)
    out: list[dict] = []
    for section in parser.sections():
        sec = parser[section]
        out.append(
            {
                "clinic_id": section,
                "nyha_focus": sec["nyha_focus"],
                "discharges": sec.getint("discharges"),
                "readmissions_30d": sec.getint("readmissions_30d"),
            }
        )
    return out


def _load_directives() -> dict[str, dict]:
    parser = configparser.ConfigParser()
    parser.read_string(_DIRECTIVE_INI)
    result: dict[str, dict] = {}
    for q_key in parser.sections():
        sec = parser[q_key]
        item: dict = {
            "marker": "HF_BINDING_RECONCILIATION",
            "quarter": q_key,
            "seq": sec.getint("seq"),
            "clinic_id": sec["clinic_id"],
            "action": sec["action"],
        }
        if "delta_key" in sec:
            item[sec["delta_key"]] = sec.getint("delta_val")
        item["note"] = sec["note"]
        result[q_key] = item
    return result


CLINICS: list[dict] = _load_clinics()
QUARTER_DIRECTIVES: dict[str, dict] = _load_directives()
