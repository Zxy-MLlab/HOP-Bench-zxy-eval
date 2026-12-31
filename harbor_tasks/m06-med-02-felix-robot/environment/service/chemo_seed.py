"""Seed data for m06-med-02-felix-robot (Clinical Pharmacy Chemotherapy Dose-Dispense 2PC)."""

SHIFT_ID = "ONC-SHIFT-2026-11B"
HOOD_BAY = "ISO-CLASS5-HOOD-03"
PHARMACY_SEAL = "ONC-PHARM-SEAL-9021"

PRE_COMMIT_503_ORDER = "CHM-205"
POST_COMMIT_504_ORDER = "CHM-206"
STALE_VERSION_409_ORDER = "CHM-204"

PRE_COMMIT_503_ORDERS = ("CHM-202", "CHM-205")
POST_COMMIT_504_ORDERS = ("CHM-206", "CHM-208")
STALE_VERSION_409_ORDERS = ("CHM-201", "CHM-204")

ORDERS = [
    {
        "order_id": "CHM-201",
        "regimen": "FOLFOX-6 Oxaliplatin",
        "dose_mg": 150,
        "anc_k_ul": 2.4,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
    {
        "order_id": "CHM-202",
        "regimen": "R-CHOP Rituximab",
        "dose_mg": 680,
        "anc_k_ul": 3.1,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
    {
        "order_id": "CHM-203",
        "regimen": "FOLFIRINOX Irinotecan",
        "dose_mg": 120,
        "anc_k_ul": 0.4,
        "clinical_status": "CONTRAINDICATED",
        "hold_reason": "Severe neutropenia (ANC 0.4 K/uL < 1.5 threshold)",
    },
    {
        "order_id": "CHM-204",
        "regimen": "AC-T Doxorubicin",
        "dose_mg": 105,
        "anc_k_ul": 2.8,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
    {
        "order_id": "CHM-205",
        "regimen": "Carboplatin-Paclitaxel",
        "dose_mg": 450,
        "anc_k_ul": 2.2,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
    {
        "order_id": "CHM-206",
        "regimen": "Gemcitabine-Cisplatin",
        "dose_mg": 1800,
        "anc_k_ul": 2.6,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
    {
        "order_id": "CHM-207",
        "regimen": "Docetaxel Monotherapy",
        "dose_mg": 90,
        "anc_k_ul": 1.9,
        "clinical_status": "CONTRAINDICATED",
        "hold_reason": "Hepatic bilirubin 4.2 mg/dL exceeds 1.5x ULN",
    },
    {
        "order_id": "CHM-208",
        "regimen": "Pembrolizumab IV",
        "dose_mg": 200,
        "anc_k_ul": 3.5,
        "clinical_status": "CLEARED",
        "hold_reason": "",
    },
]
