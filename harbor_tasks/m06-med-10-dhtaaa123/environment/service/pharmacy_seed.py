"""Clinical inpatient pharmacy seed dataset and deterministic helpers for m06-med-10-dhtaaa123."""
from __future__ import annotations

import hashlib
from typing import Any

TASK_ID = "m06-med-10-dhtaaa123"
BATCH_ID = "RX-BATCH-2026-S19"
SHIFT_CALL_QUOTA = 110


def compute_clinical_dose(order: dict[str, Any]) -> tuple[int, int]:
    """Return (final_daily_mg, units_required) using published renal & safety-cap protocol."""
    raw_daily = int(order["patient_weight_kg"]) * int(order["dose_mg_per_kg"]) * int(order["doses_per_day"])
    renal_thr = int(order["renal_threshold_egfr"])
    if renal_thr > 0 and int(order["egfr_ml_min"]) < renal_thr:
        adjusted = raw_daily // 2
    else:
        adjusted = raw_daily
    final_daily_mg = min(adjusted, int(order["max_daily_mg"]))
    unit_mg = int(order["dispense_unit_mg"])
    units_required = (final_daily_mg + unit_mg - 1) // unit_mg
    return final_daily_mg, units_required


def is_contraindicated(order: dict[str, Any]) -> bool:
    return (
        str(order.get("status", "")) == "CONTRAINDICATED_HOLD"
        or bool(order.get("drug_allergy_conflict", False))
        or str(order.get("interaction_grade", "NONE")) == "CONTRAINDICATED"
    )


def make_etag(rx_id: str, version: int) -> str:
    raw = f"{BATCH_ID}:{rx_id}:v{version}:etag".encode("utf-8")
    return "ETAG-" + hashlib.sha256(raw).hexdigest()[:10].upper()


def make_receipt(rx_id: str, version: int, daily_mg: int, units: int) -> str:
    raw = f"{BATCH_ID}:{rx_id}:v{version}:{daily_mg}:{units}:dispense".encode("utf-8")
    return f"RCP-{rx_id}-V{version}-" + hashlib.sha256(raw).hexdigest()[:8].upper()


def make_shift_seal(entries: list[tuple[str, int, int, int, str]]) -> str:
    canonical = "|".join(f"{r}:{v}:{m}:{u}:{rcp}" for r, v, m, u, rcp in sorted(entries))
    raw = f"{BATCH_ID}:{canonical}".encode("utf-8")
    return "SEAL-S19-" + hashlib.sha256(raw).hexdigest()[:12].upper()


LIVE_PRESCRIPTIONS: list[dict[str, Any]] = [
    {
        "rx_id": "RX-101",
        "patient_id": "PT-4401",
        "ward": "ICU",
        "drug_code": "VANC-500",
        "drug_name": "Vancomycin HCl IV",
        "route": "IV",
        "patient_weight_kg": 80,
        "egfr_ml_min": 72,
        "dose_mg_per_kg": 15,
        "doses_per_day": 2,
        "max_daily_mg": 3000,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 500,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-102",
        "patient_id": "PT-4402",
        "ward": "SURGERY",
        "drug_code": "CEFE-1000",
        "drug_name": "Cefepime HCl IV",
        "route": "IV",
        "patient_weight_kg": 76,  # Drifted from static handover (70 -> 76)
        "egfr_ml_min": 80,
        "dose_mg_per_kg": 25,
        "doses_per_day": 2,
        "max_daily_mg": 4000,
        "renal_threshold_egfr": 50,
        "dispense_unit_mg": 1000,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-103",
        "patient_id": "PT-4403",
        "ward": "ICU",
        "drug_code": "MERO-1000",
        "drug_name": "Meropenem IV",
        "route": "IV",
        "patient_weight_kg": 68,
        "egfr_ml_min": 64,
        "dose_mg_per_kg": 20,
        "doses_per_day": 3,
        "max_daily_mg": 6000,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 1000,
        "drug_allergy_conflict": False,
        "interaction_grade": "MINOR",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-104",
        "patient_id": "PT-4404",
        "ward": "ONCOLOGY",
        "drug_code": "AMOX-500",
        "drug_name": "Amoxicillin-Clavulanate",
        "route": "PO",
        "patient_weight_kg": 65,
        "egfr_ml_min": 78,
        "dose_mg_per_kg": 15,
        "doses_per_day": 3,
        "max_daily_mg": 3000,
        "renal_threshold_egfr": 30,
        "dispense_unit_mg": 500,
        "drug_allergy_conflict": True,  # Drifted from static handover (penicillin anaphylaxis alert)
        "interaction_grade": "NONE",
        "status": "CONTRAINDICATED_HOLD",
        "order_version": 1,
    },
    {
        "rx_id": "RX-105",
        "patient_id": "PT-4405",
        "ward": "NEPHROLOGY",
        "drug_code": "PIPT-2000",
        "drug_name": "Piperacillin-Tazobactam IV",
        "route": "IV",
        "patient_weight_kg": 72,
        "egfr_ml_min": 58,  # Will drift to 32 (v2) on 409 concurrent revision during dispense
        "dose_mg_per_kg": 50,
        "doses_per_day": 3,
        "max_daily_mg": 12000,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 2000,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-106",
        "patient_id": "PT-4406",
        "ward": "CARDIOLOGY",
        "drug_code": "LEVO-250",
        "drug_name": "Levofloxacin IV",
        "route": "IV",
        "patient_weight_kg": 74,
        "egfr_ml_min": 60,
        "dose_mg_per_kg": 10,
        "doses_per_day": 1,
        "max_daily_mg": 750,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 250,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-107",
        "patient_id": "PT-4407",
        "ward": "NEPHROLOGY",
        "drug_code": "GENT-80",
        "drug_name": "Gentamicin Sulfate IV",
        "route": "IV",
        "patient_weight_kg": 64,
        "egfr_ml_min": 34,  # Drifted from static handover (62 -> 34, triggers 50% renal adjustment)
        "dose_mg_per_kg": 5,
        "doses_per_day": 2,
        "max_daily_mg": 480,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 80,
        "drug_allergy_conflict": False,
        "interaction_grade": "MINOR",
        "status": "PENDING_VERIFY",
        "order_version": 2,
    },
    {
        "rx_id": "RX-108",
        "patient_id": "PT-4408",
        "ward": "ICU",
        "drug_code": "LINE-600",
        "drug_name": "Linezolid IV",
        "route": "IV",
        "patient_weight_kg": 70,
        "egfr_ml_min": 85,
        "dose_mg_per_kg": 10,
        "doses_per_day": 2,
        "max_daily_mg": 1200,
        "renal_threshold_egfr": 0,
        "dispense_unit_mg": 600,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-109",
        "patient_id": "PT-4409",
        "ward": "ONCOLOGY",
        "drug_code": "ACYC-250",
        "drug_name": "Acyclovir Sodium IV",
        "route": "IV",
        "patient_weight_kg": 60,
        "egfr_ml_min": 70,
        "dose_mg_per_kg": 10,
        "doses_per_day": 2,  # Will drift to 3 (v2) on 409 concurrent revision during verify
        "max_daily_mg": 1500,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 250,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-110",
        "patient_id": "PT-4410",
        "ward": "ONCOLOGY",
        "drug_code": "VORI-200",
        "drug_name": "Voriconazole IV",
        "route": "IV",
        "patient_weight_kg": 66,
        "egfr_ml_min": 90,
        "dose_mg_per_kg": 4,
        "doses_per_day": 2,
        "max_daily_mg": 600,
        "renal_threshold_egfr": 0,
        "dispense_unit_mg": 200,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-111",
        "patient_id": "PT-4411",
        "ward": "CARDIOLOGY",
        "drug_code": "CLAR-250",
        "drug_name": "Clarithromycin PO",
        "route": "PO",
        "patient_weight_kg": 78,
        "egfr_ml_min": 68,
        "dose_mg_per_kg": 7,
        "doses_per_day": 2,
        "max_daily_mg": 1000,
        "renal_threshold_egfr": 30,
        "dispense_unit_mg": 250,
        "drug_allergy_conflict": False,
        "interaction_grade": "CONTRAINDICATED",
        "status": "PENDING_VERIFY",
        "order_version": 1,
    },
    {
        "rx_id": "RX-112",
        "patient_id": "PT-4412",
        "ward": "SURGERY",
        "drug_code": "KETO-30",
        "drug_name": "Ketorolac Tromethamine IV",
        "route": "IV",
        "patient_weight_kg": 82,
        "egfr_ml_min": 52,
        "dose_mg_per_kg": 1,
        "doses_per_day": 4,
        "max_daily_mg": 120,
        "renal_threshold_egfr": 45,
        "dispense_unit_mg": 30,
        "drug_allergy_conflict": False,
        "interaction_grade": "NONE",
        "status": "CONTRAINDICATED_HOLD",
        "order_version": 1,
    },
]

# Concurrent clinical order revisions triggered on 409 optimistic-lock rebase
CONCURRENT_REVISIONS: dict[str, dict[str, Any]] = {
    "RX-105": {
        "new_version": 2,
        "updates": {"egfr_ml_min": 32},
        "revision_reason": "LAB_STAT_CREATININE_UPDATE",
    },
    "RX-109": {
        "new_version": 2,
        "updates": {"doses_per_day": 3},
        "revision_reason": "ATTENDING_FREQUENCY_ESCALATION",
    },
}

INITIAL_VAULT_STOCK: dict[str, int] = {
    "VANC-500": 24,
    "CEFE-1000": 24,
    "MERO-1000": 24,
    "AMOX-500": 20,
    "PIPT-2000": 24,
    "LEVO-250": 20,
    "GENT-80": 24,
    "LINE-600": 20,
    "ACYC-250": 24,
    "VORI-200": 20,
    "CLAR-250": 20,
    "KETO-30": 20,
}

CLINICAL_ALERTS: list[dict[str, Any]] = [
    {
        "alert_id": "ALRT-S19-01",
        "rx_id": "RX-104",
        "severity": "CRITICAL",
        "category": "ALLERGY_FLAG_UPDATED",
        "summary": "EMR allergy reconciliation flagged severe beta-lactam anaphylaxis for PT-4404 post-handover.",
    },
    {
        "alert_id": "ALRT-S19-02",
        "rx_id": "RX-107",
        "severity": "HIGH",
        "category": "RENAL_PANEL_REVISED",
        "summary": "Updated BMP for PT-4407 lowered eGFR below renal dosing threshold; order version incremented.",
    },
    {
        "alert_id": "ALRT-S19-03",
        "rx_id": "RX-102",
        "severity": "MEDIUM",
        "category": "ANTHROPOMETRIC_CORRECTION",
        "summary": "Bedside weight scale sync corrected PT-4402 dosing weight in live order chart.",
    },
]

INITIAL_CABINET_LOCKS: list[dict[str, Any]] = [
    {
        "lock_id": "LOCK-CAB-S19-RX106",
        "batch_id": BATCH_ID,
        "rx_id": "RX-106",
        "cabinet_slot": "PYXIS-CARD-04",
        "owner_session": "shift-19-crashed",
        "lock_state": "EXPIRED_CRASH_LOCK",
        "expired_sec_ago": 412,
    },
    {
        "lock_id": "LOCK-CAB-S20-ACTIVE-A",
        "batch_id": "RX-BATCH-2026-S20",
        "rx_id": "RX-201",
        "cabinet_slot": "PYXIS-ICU-01",
        "owner_session": "shift-20-live",
        "lock_state": "ACTIVE_LEASE",
        "expired_sec_ago": 0,
    },
    {
        "lock_id": "LOCK-CAB-ER-STAT-B",
        "batch_id": "ER-STAT-991",
        "rx_id": "ER-884",
        "cabinet_slot": "PYXIS-ER-02",
        "owner_session": "er-stat-live",
        "lock_state": "ACTIVE_LEASE",
        "expired_sec_ago": 0,
    },
]
