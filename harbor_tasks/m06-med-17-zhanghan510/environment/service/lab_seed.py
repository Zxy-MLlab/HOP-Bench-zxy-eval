"""Seed data for m06-med-17-zhanghan510 (Hospital Lab Reference-Sample Cold-Courier 2PC Dispatch)."""
from __future__ import annotations

RUN_ID = "LAB-REF-2026-W19"
COURIER_ROUTE = "REGIONAL-REF-NORTH-02"
MAX_VIALS_CAPACITY = 300
CLIA_MANIFEST_SEAL = "CLIA-SEAL-9025"

PRE_COMMIT_503_BATCH = "SPEC-204"
POST_COMMIT_504_BATCH = "SPEC-206"

BATCHES = [
    {
        "batch_id": "SPEC-201",
        "assay_panel": "Comprehensive Metabolic Serum",
        "qc_status": "VALID",
        "vial_count": 16,
        "target_temp_c": -20,
    },
    {
        "batch_id": "SPEC-202",
        "assay_panel": "Potassium / LDH Plasma",
        "qc_status": "HEMOLYSED",
        "vial_count": 10,
        "target_temp_c": 4,
    },
    {
        "batch_id": "SPEC-203",
        "assay_panel": "BRCA1/2 Whole-Blood DNA",
        "qc_status": "VALID",
        "vial_count": 24,
        "target_temp_c": 4,
    },
    {
        "batch_id": "SPEC-204",
        "assay_panel": "CSF Oligoclonal Bands",
        "qc_status": "VALID",
        "vial_count": 18,
        "target_temp_c": -80,
    },
    {
        "batch_id": "SPEC-205",
        "assay_panel": "Hepatic Viral Load PCR",
        "qc_status": "VALID",
        "vial_count": 32,
        "target_temp_c": -20,
    },
    {
        "batch_id": "SPEC-206",
        "assay_panel": "Autoimmune ANA Reflex Panel",
        "qc_status": "VALID",
        "vial_count": 20,
        "target_temp_c": 4,
    },
    {
        "batch_id": "SPEC-207",
        "assay_panel": "Coagulation Citrate Tube",
        "qc_status": "REJECTED",
        "vial_count": 12,
        "target_temp_c": 4,
    },
    {
        "batch_id": "SPEC-208",
        "assay_panel": "Endocrine Catecholamines",
        "qc_status": "VALID",
        "vial_count": 14,
        "target_temp_c": -80,
    },
]
