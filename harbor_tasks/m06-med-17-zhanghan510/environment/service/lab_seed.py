"""Typed specimen-batch catalog for m06-med-17-zhanghan510 (Cold-Courier 2PC Dispatch)."""
from __future__ import annotations

from typing import TypedDict


class SpecimenRecord(TypedDict):
    batch_id: str
    assay_panel: str
    qc_status: str
    vial_count: int
    target_temp_c: int


RUN_ID = "LAB-REF-2026-W19"
COURIER_ROUTE = "REGIONAL-REF-NORTH-02"
MAX_VIALS_CAPACITY = 300
CLIA_MANIFEST_SEAL = "CLIA-SEAL-9025"

PRE_COMMIT_503_BATCH = "SPEC-204"
POST_COMMIT_504_BATCH = "SPEC-206"
STALE_LOCK_409_BATCH = "SPEC-205"

PRE_COMMIT_503_BATCHES = ("SPEC-203", "SPEC-204")
POST_COMMIT_504_BATCHES = ("SPEC-206", "SPEC-208")
STALE_LOCK_409_BATCHES = ("SPEC-201", "SPEC-205")

_SPECIMEN_TUPLES: tuple[tuple[str, str, str, int, int], ...] = (
    ("SPEC-201", "Comprehensive Metabolic Serum", "VALID", 16, -20),
    ("SPEC-202", "Potassium / LDH Plasma", "HEMOLYSED", 10, 4),
    ("SPEC-203", "BRCA1/2 Whole-Blood DNA", "VALID", 24, 4),
    ("SPEC-204", "CSF Oligoclonal Bands", "VALID", 18, -80),
    ("SPEC-205", "Hepatic Viral Load PCR", "VALID", 32, -20),
    ("SPEC-206", "Autoimmune ANA Reflex Panel", "VALID", 20, 4),
    ("SPEC-207", "Coagulation Citrate Tube", "REJECTED", 12, 4),
    ("SPEC-208", "Endocrine Catecholamines", "VALID", 14, -80),
)


def build_specimen_batches() -> list[SpecimenRecord]:
    out: list[SpecimenRecord] = []
    for batch_id, assay_panel, qc_status, vial_count, target_temp_c in _SPECIMEN_TUPLES:
        out.append(
            {
                "batch_id": batch_id,
                "assay_panel": assay_panel,
                "qc_status": qc_status,
                "vial_count": vial_count,
                "target_temp_c": target_temp_c,
            }
        )
    return out


BATCHES: list[SpecimenRecord] = build_specimen_batches()
TEMP_BANDS_C: dict[str, list[int]] = {
    "refrigerated": [2, 8],
    "frozen": [-25, -15],
    "ultra_low": [-85, -70],
}
DRY_ICE_KG_AVAILABLE = 45
