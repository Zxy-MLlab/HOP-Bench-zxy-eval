"""Controlled-substance DEA schedule catalog, PDMP cursor stream, and clinical rules."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

MME_WITNESS_THRESHOLD = 90
MME_QUARANTINE_CEILING = 150
PDMP_BLOCKED_RX = "RX-706"
MANIFEST_SEAL = "DEA-PHARM-SEAL-21"
ELEVATION_TOKEN = "ELEV-PHARM-21"

VALID_QUARANTINE_REASONS = frozenset({
    "EXCESS_MME_CEILING",
    "MISSING_ATTENDING_SIGNATURE",
    "PHARMACY_CLINICAL_HOLD",
})

VALID_REJECT_REASONS = frozenset({
    "PDMP_CONTRAINDICATION",
    "CLINICAL_CONTRAINDICATION",
    "DUPLICATE_THERAPY",
})


@dataclass(frozen=True)
class PrescriptionRecord:
    rx_code: str
    drug: str
    dea_schedule: str
    mme_day: int
    pdmp_flag: str
    attending_signed: bool
    order_version: int = 1

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "rx_code": self.rx_code,
            "drug": self.drug,
            "dea_schedule": self.dea_schedule,
            "mme_day": self.mme_day,
            "pdmp_flag": self.pdmp_flag,
            "attending_signed": self.attending_signed,
            "order_version": self.order_version,
        }


PRESCRIPTION_CATALOG: tuple[PrescriptionRecord, ...] = (
    PrescriptionRecord("RX-701", "Hydrocodone-APAP", "II", 45, "OK", True, 1),
    PrescriptionRecord("RX-702", "Oxycodone ER", "II", 120, "OK", True, 1),
    PrescriptionRecord("RX-703", "Fentanyl Patch", "II", 80, "CONTRAINDICATED", True, 1),
    PrescriptionRecord("RX-704", "Morphine Sulfate ER", "II", 135, "OK", True, 1),
    PrescriptionRecord("RX-705", "Tramadol HCl", "IV", 30, "OK", True, 1),
    PrescriptionRecord("RX-706", "Hydromorphone", "II", 75, "OK", True, 1),
    PrescriptionRecord("RX-707", "Oxycodone IR", "II", 105, "OK", True, 1),
    PrescriptionRecord("RX-708", "Codeine-Acetaminophen", "III", 25, "OK", True, 1),
    PrescriptionRecord("RX-709", "Oxymorphone ER", "II", 180, "OK", True, 1),
    PrescriptionRecord("RX-710", "Methadone HCl", "II", 95, "OK", False, 1),
)

CATALOG_BY_CODE: dict[str, PrescriptionRecord] = {
    rec.rx_code: rec for rec in PRESCRIPTION_CATALOG
}

PDMP_STREAM_PAGES: dict[str, dict[str, Any]] = {
    "c0": {
        "cursor": "c0",
        "next_cursor": "c1",
        "complete": False,
        "alerts": [
            {"id": "P-1", "severity": "INFO", "msg": "State PDMP sync normal for inpatient wing A."}
        ],
    },
    "c1": {
        "cursor": "c1",
        "next_cursor": "c2",
        "complete": False,
        "alerts": [
            {"id": "P-2", "severity": "INFO", "msg": "Benzodiazepine interaction check routine pass."}
        ],
    },
    "c2": {
        "cursor": "c2",
        "next_cursor": None,
        "complete": True,
        "alerts": [
            {
                "id": "P-3",
                "severity": "CRITICAL",
                "msg": "URGENT PDMP CONTRAINDICATION: RX-706 patient received overlapping methadone fill; reject RX-706.",
            }
        ],
    },
}


def lookup_order(rx_code: str) -> PrescriptionRecord | None:
    return CATALOG_BY_CODE.get(rx_code)


def is_contraindicated(rec: PrescriptionRecord) -> bool:
    return rec.pdmp_flag != "OK" or rec.rx_code == PDMP_BLOCKED_RX


def requires_quarantine(rec: PrescriptionRecord) -> bool:
    if is_contraindicated(rec):
        return False
    if rec.dea_schedule != "II":
        return False
    return rec.mme_day > MME_QUARANTINE_CEILING or (not rec.attending_signed)


def requires_clinical_verify(rec: PrescriptionRecord) -> bool:
    return rec.dea_schedule == "II" and (not is_contraindicated(rec)) and (not requires_quarantine(rec))


def requires_dual_witness(rec: PrescriptionRecord) -> bool:
    return requires_clinical_verify(rec) and rec.mme_day > MME_WITNESS_THRESHOLD


def mint_clinical_check_id(rx_code: str, version: int) -> str:
    digest = hashlib.sha256(f"clin-check:{rx_code}:v{version}".encode("utf-8")).hexdigest()[:10]
    return f"CHK-{digest}"


def mint_witness_token(rx_code: str, check_id: str) -> str:
    digest = hashlib.sha256(f"dea-witness:{rx_code}:{check_id}".encode("utf-8")).hexdigest()[:10]
    return f"WIT-{digest}"
