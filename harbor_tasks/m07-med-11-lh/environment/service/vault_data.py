"""Static domain dataset for Hospital Formulary Narcotic Vault Closeout Verification."""

from __future__ import annotations

import hashlib
import json

POLICY = {
    "policy_id": "DEA-CII-VAULT-CLOSEOUT-2026.4",
    "facility": "St. Jude Regional Medical Center",
    "shift_window": "2026-12-28T07:00:00Z/2026-12-28T19:00:00Z",
    "max_allowed_variance": 0,
    "require_witness_readback_after_submit": True,
    "require_re_readback_after_amendment": True,
    "require_preseal_invariants": True,
    "deliverable_filename": "narcotic_vault_closeout_certificate.json",
}

STATIONS = [
    {
        "station_id": "PHARM-ICU-01",
        "ward": "Adult Intensive Care Unit",
        "drug_name": "Hydromorphone 2mg/mL Vial",
        "lot_number": "HYD-2026-A1",
        "opening_units": 48,
        "dispensed_units": 11,
        "documented_waste": 3,
        "physical_count": 32,
    },
    {
        "station_id": "PHARM-OR-02",
        "ward": "Main Operating Room Suite",
        "drug_name": "Hydromorphone 2mg/mL Vial",
        "lot_number": "HYD-2026-A1",
        "opening_units": 64,
        "dispensed_units": 19,
        "documented_waste": 4,
        "physical_count": 40,
    },
    {
        "station_id": "PHARM-ED-03",
        "ward": "Emergency Department Trauma Bay",
        "drug_name": "Fentanyl 50mcg/mL Ampoule",
        "lot_number": "FEN-2026-B4",
        "opening_units": 80,
        "dispensed_units": 27,
        "documented_waste": 5,
        "physical_count": 48,
    },
    {
        "station_id": "PHARM-ONC-04",
        "ward": "Inpatient Oncology Infusion",
        "drug_name": "Morphine 4mg/mL Syringe",
        "lot_number": "MOR-2026-C2",
        "opening_units": 52,
        "dispensed_units": 14,
        "documented_waste": 2,
        "physical_count": 33,
    },
    {
        "station_id": "PHARM-NICU-05",
        "ward": "Neonatal Intensive Care Unit",
        "drug_name": "Fentanyl 50mcg/mL Ampoule",
        "lot_number": "FEN-2026-B4",
        "opening_units": 30,
        "dispensed_units": 6,
        "documented_waste": 4,
        "physical_count": 19,
    },
    {
        "station_id": "PHARM-PACU-06",
        "ward": "Post-Anesthesia Care Unit",
        "drug_name": "Oxycodone 5mg Unit-Dose Tab",
        "lot_number": "OXY-2026-D7",
        "opening_units": 120,
        "dispensed_units": 38,
        "documented_waste": 2,
        "physical_count": 80,
    },
    {
        "station_id": "PHARM-MED-07",
        "ward": "General Medicine 7-North",
        "drug_name": "Morphine 4mg/mL Syringe",
        "lot_number": "MOR-2026-C2",
        "opening_units": 70,
        "dispensed_units": 22,
        "documented_waste": 3,
        "physical_count": 43,
    },
    {
        "station_id": "PHARM-CATH-08",
        "ward": "Cardiac Catheterization Lab",
        "drug_name": "Fentanyl 50mcg/mL Ampoule",
        "lot_number": "FEN-2026-B4",
        "opening_units": 44,
        "dispensed_units": 15,
        "documented_waste": 2,
        "physical_count": 26,
    },
]

PENDING_WITNESS_LOGS = [
    {"witness_id": "WIT-01", "station_id": "PHARM-ICU-01", "waste_units": 2, "witness_badge": "RN-4412", "reason": "partial_vial_discard"},
    {"witness_id": "WIT-02", "station_id": "PHARM-OR-02", "waste_units": 1, "witness_badge": "CRNA-1187", "reason": "case_cancellation_waste"},
    {"witness_id": "WIT-03", "station_id": "PHARM-ONC-04", "waste_units": 3, "witness_badge": "RN-5029", "reason": "pca_cassette_flush"},
    {"witness_id": "WIT-04", "station_id": "PHARM-NICU-05", "waste_units": 1, "witness_badge": "RN-2204", "reason": "weight_based_remainder"},
    {"witness_id": "WIT-05", "station_id": "PHARM-MED-07", "waste_units": 2, "witness_badge": "RN-6133", "reason": "refused_dose_discard"},
    {"witness_id": "WIT-06", "station_id": "PHARM-CATH-08", "waste_units": 1, "witness_badge": "RN-3890", "reason": "post_procedure_waste"},
]

LATE_ADC_DELTA = {
    "delta_id": "ADC-OR02-9914",
    "station_id": "PHARM-OR-02",
    "event_type": "late_turnover_dispense",
    "delta_units": -3,
    "authoritative_count": 37,
    "submitted_count_before_amend": 40,
    "witness_badge": "RN-K.PATEL",
    "recorded_at": "2026-12-28T18:59:42Z",
    "note": "Emergency OR-2 turnover draw flushed from ADC buffer after initial closeout batch submission.",
}


def compute_seal_digest(final_counts: dict[str, int], delta_id: str | None) -> str:
    payload = {
        "policy_id": POLICY["policy_id"],
        "delta_id": delta_id,
        "final_counts": {k: int(final_counts[k]) for k in sorted(final_counts)},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


# Attribution transfers affect the closing certificate, never the physical ledger.
# Source and destination are stations carrying the same lot.
def custody_journal(revised):
    def entry(ticket, rev, source, target, units, state="POSTED"):
        return dict(ticket=ticket, version=rev, source=STATIONS[source - 1]["station_id"],
                    target=STATIONS[target - 1]["station_id"], units=units, state=state)

    rows = [entry("T8", 1, 1, 2, 5), entry("T9", 1, 2, 1, 3),
            entry("T2", 1, 3, 5, 7), entry("T4", 1, 5, 8, 4),
            entry("T6", 1, 8, 3, 5), entry("T3", 1, 4, 7, 6),
            entry("T1", 1, 7, 4, 6)]
    if revised:
        rows[:0] = [entry("T2", 2, 3, 8, 7), entry("T3", 2, 4, 7, 6, "VOID"),
                    entry("T8", 2, 1, 2, 4), entry("T9", 2, 2, 1, 2)]
    return rows
