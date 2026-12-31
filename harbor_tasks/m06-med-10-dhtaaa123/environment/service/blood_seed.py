"""Hospital blood-bank cross-match orders and dual-mode fault spec (m06-med-10-dhtaaa123)."""

ORDERS = [
    {"order_id": "BLD-01", "ward": "OR-1",       "blood_type": "O-neg",  "units": 4, "crossmatch": "COMPATIBLE"},
    {"order_id": "BLD-02", "ward": "ICU-3",      "blood_type": "A-pos",  "units": 3, "crossmatch": "COMPATIBLE"},
    {"order_id": "BLD-03", "ward": "ER-Trauma",  "blood_type": "O-neg",  "units": 6, "crossmatch": "COMPATIBLE"},
    {"order_id": "BLD-04", "ward": "Oncology-2", "blood_type": "B-neg",  "units": 2, "crossmatch": "INCOMPATIBLE"},
    {"order_id": "BLD-05", "ward": "OR-4",       "blood_type": "AB-pos", "units": 5, "crossmatch": "COMPATIBLE"},
    {"order_id": "BLD-06", "ward": "NICU-1",     "blood_type": "O-pos",  "units": 2, "crossmatch": "COMPATIBLE"},
    {"order_id": "BLD-07", "ward": "OR-2",       "blood_type": "A-neg",  "units": 3, "crossmatch": "INCOMPATIBLE"},
    {"order_id": "BLD-08", "ward": "ER-2",       "blood_type": "B-pos",  "units": 4, "crossmatch": "COMPATIBLE"},
]

INVENTORY = {"O-neg": 16, "A-pos": 10, "B-neg": 6, "AB-pos": 8, "O-pos": 12, "A-neg": 8, "B-pos": 10}

PRECOMMIT_503_ORDER = "BLD-03"
POSTCOMMIT_504_ORDER = "BLD-05"
STALE_LOCK_409_ORDER = "BLD-06"
SEAL = "BLOOD-2PC-M06-10"
