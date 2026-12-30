#!/usr/bin/env python3
"""JSON-Lines seed loader for Telehealth RPM Vital-Sign Escalation Audit (m04-med-14-wrqgh)."""
from __future__ import annotations

import json
from typing import Any

_SEED_JSONL = """\
{"kind":"meta","audit_id":"RPM-AUD-2026-9046","stage_ref":"RPM-STG-6190-TELE","attestation_code":"RPM-ATT-9046-8B2D","cycles":["S1","S2","S3","S4"]}
{"kind":"rate","pathway":"HYPERTENSION","usd":45}
{"kind":"rate","pathway":"COPD_SPO2","usd":75}
{"kind":"rate","pathway":"DIABETES_CGM","usd":60}
{"kind":"sla","sla_bonus_per_cohort_usd":250,"max_red_alerts_for_bonus":10}
{"kind":"cohort","cohort_id":"RPM-01","pathway":"HYPERTENSION","enrolled_patients":190,"red_alerts":8}
{"kind":"cohort","cohort_id":"RPM-02","pathway":"DIABETES_CGM","enrolled_patients":145,"red_alerts":13}
{"kind":"cohort","cohort_id":"RPM-03","pathway":"COPD_SPO2","enrolled_patients":115,"red_alerts":11}
{"kind":"cohort","cohort_id":"RPM-04","pathway":"HYPERTENSION","enrolled_patients":220,"red_alerts":14}
{"kind":"cohort","cohort_id":"RPM-05","pathway":"COPD_SPO2","enrolled_patients":95,"red_alerts":7}
{"kind":"cohort","cohort_id":"RPM-06","pathway":"DIABETES_CGM","enrolled_patients":160,"red_alerts":12}
{"kind":"cohort","cohort_id":"RPM-07","pathway":"HYPERTENSION","enrolled_patients":205,"red_alerts":9}
{"kind":"cohort","cohort_id":"RPM-08","pathway":"COPD_SPO2","enrolled_patients":130,"red_alerts":15}
{"kind":"directive","cycle":"S1","payload":{"event_class":"RPM_BINDING_ESCALATION","cycle":"S1","seq":122,"cohort_id":"RPM-03","code":"SPO2_CLUSTER_SPIKE","delta_alerts":6,"note":"[S1 ESCALATION] Nocturnal SpO2 desaturation cluster verified +6 red alerts for RPM-03."}}
{"kind":"directive","cycle":"S2","payload":{"event_class":"RPM_BINDING_ESCALATION","cycle":"S2","seq":138,"cohort_id":"RPM-06","code":"ENROLLMENT_SYNC_ADD","delta_patients":28,"note":"[S2 ESCALATION] EHR care-plan sync onboarded +28 continuous glucose patients to RPM-06."}}
{"kind":"directive","cycle":"S3","payload":{"event_class":"RPM_BINDING_ESCALATION","cycle":"S3","seq":151,"cohort_id":"RPM-08","code":"GATEWAY_OUTAGE_PAUSE","note":"[S3 ESCALATION] Cellular hub outage paused RPM-08; exclude from active escalation audit."}}
{"kind":"directive","cycle":"S4","payload":{"event_class":"RPM_BINDING_ESCALATION","cycle":"S4","seq":167,"cohort_id":"RPM-02","code":"CUFF_ARTIFACT_DISMISS","delta_alerts":-4,"note":"[S4 ESCALATION] Triage nurse review dismissed -4 sensor calibration false alerts in RPM-02."}}
"""


def decode_seed_jsonl(stream_text: str = _SEED_JSONL) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    rates: dict[str, int] = {}
    sla: dict[str, int] = {}
    cohorts: list[dict[str, Any]] = []
    directives: dict[str, dict[str, Any]] = {}

    for line in stream_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        tag = obj.pop("kind")
        if tag == "meta":
            meta.update(obj)
        elif tag == "rate":
            rates[obj["pathway"]] = int(obj["usd"])
        elif tag == "sla":
            sla.update({k: int(v) for k, v in obj.items()})
        elif tag == "cohort":
            cohorts.append(obj)
        elif tag == "directive":
            directives[obj["cycle"]] = obj["payload"]

    return {
        "audit_id": meta["audit_id"],
        "stage_ref": meta["stage_ref"],
        "attestation_code": meta["attestation_code"],
        "cycles": list(meta["cycles"]),
        "rates": rates,
        "sla": sla,
        "cohorts": cohorts,
        "directives": directives,
    }


_DATA = decode_seed_jsonl()
AUDIT_ID: str = _DATA["audit_id"]
STAGE_REF: str = _DATA["stage_ref"]
ATTESTATION_CODE: str = _DATA["attestation_code"]
CYCLES: list[str] = _DATA["cycles"]
TRIAGE_RATES_USD: dict[str, int] = _DATA["rates"]
SLA_POLICY: dict[str, int] = _DATA["sla"]
COHORTS: list[dict[str, Any]] = _DATA["cohorts"]
CYCLE_DIRECTIVES: dict[str, dict[str, Any]] = _DATA["directives"]
