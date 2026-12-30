"""ICU sepsis antibiotic stewardship 3-shift dataset (m08-med-03-kindness-7)."""

OPENING_MG = {
    "ICU-01": 2000, "ICU-02": 1500, "ICU-03": 3000, "ICU-04": 1000,
    "ICU-05": 2500, "ICU-06": 1750, "ICU-07": 2250, "ICU-08": 1250,
}

SHIFT_ORDERS = {
    "DAY": [
        {"bed": "ICU-01", "delta_mg": 1000, "status": "ADMINISTERED"},
        {"bed": "ICU-03", "delta_mg": -500, "status": "RENAL_REDUCE"},
        {"bed": "ICU-05", "delta_mg": 500,  "status": "ADMINISTERED"},
        {"bed": "ICU-02", "delta_mg": 750,  "status": "HELD_PENDING_LAB"},
    ],
    "EVENING": [
        {"bed": "ICU-02", "delta_mg": 1000, "status": "ADMINISTERED"},
        {"bed": "ICU-04", "delta_mg": 500,  "status": "ADMINISTERED"},
        {"bed": "ICU-06", "delta_mg": -250, "status": "RENAL_REDUCE"},
        {"bed": "ICU-07", "delta_mg": 1000, "status": "HELD_PENDING_LAB"},
    ],
    "NIGHT": [
        {"bed": "ICU-07", "delta_mg": 750,  "status": "ADMINISTERED"},
        {"bed": "ICU-08", "delta_mg": 500,  "status": "ADMINISTERED"},
        {"bed": "ICU-01", "delta_mg": -500, "status": "RENAL_REDUCE"},
        {"bed": "ICU-05", "delta_mg": 1000, "status": "ADMINISTERED"},
    ],
}

SEAL_CODE = "ICU-ABX-M08-03"
