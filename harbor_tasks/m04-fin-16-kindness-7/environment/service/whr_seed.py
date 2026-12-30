"""Commodity warehouse receipt seed data & monthly directives (m04-fin-16-kindness-7)."""

LOTS = [
    {"lot_id": "WHR-101", "metal": "COPPER",   "metric_tons": 400, "storage_days": 90,  "grade_tier": "PRIME"},
    {"lot_id": "WHR-102", "metal": "ALUMINUM", "metric_tons": 600, "storage_days": 100, "grade_tier": "PRIME"},
    {"lot_id": "WHR-103", "metal": "ZINC",     "metric_tons": 350, "storage_days": 80,  "grade_tier": "OFF_GRADE"},
    {"lot_id": "WHR-104", "metal": "NICKEL",   "metric_tons": 200, "storage_days": 90,  "grade_tier": "PRIME"},
    {"lot_id": "WHR-105", "metal": "COPPER",   "metric_tons": 500, "storage_days": 60,  "grade_tier": "PRIME"},
    {"lot_id": "WHR-106", "metal": "ALUMINUM", "metric_tons": 550, "storage_days": 80,  "grade_tier": "PRIME"},
    {"lot_id": "WHR-107", "metal": "ZINC",     "metric_tons": 300, "storage_days": 120, "grade_tier": "PRIME"},
    {"lot_id": "WHR-108", "metal": "NICKEL",   "metric_tons": 250, "storage_days": 100, "grade_tier": "OFF_GRADE"},
]

TARIFFS = {
    "COPPER": 50,
    "ALUMINUM": 40,
    "ZINC": 45,
    "NICKEL": 80,
}

GRADE_RULES = {
    "off_grade_surcharge_usd": 1800,
    "bulk_discount_tons": 500,
    "bulk_discount_usd": 1500,
}

MONTH_DIRECTIVES = {
    "M1": {
        "record_type": "WAREHOUSE_CUSTODY_DIRECTIVE",
        "month": "M1",
        "lot_id": "WHR-102",
        "directive": "PARTIAL_LOADOUT",
        "delta_tons": -150,
        "detail": "Rotterdam bay-4 partial loadout dispatched 150 MT from WHR-102 (600 -> 450 MT), forfeiting bulk discount.",
    },
    "M2": {
        "record_type": "WAREHOUSE_CUSTODY_DIRECTIVE",
        "month": "M2",
        "lot_id": "WHR-105",
        "directive": "GRADE_DOWNGRADE",
        "new_grade": "OFF_GRADE",
        "detail": "Surface oxidation assay downgraded WHR-105 from PRIME to OFF_GRADE, incurring conditioning surcharge.",
    },
    "M3": {
        "record_type": "WAREHOUSE_CUSTODY_DIRECTIVE",
        "month": "M3",
        "lot_id": "WHR-108",
        "directive": "WARRANT_CANCELLED",
        "detail": "Physical delivery warrant cancelled for WHR-108; exclude lot from active storage accrual.",
    },
    "M4": {
        "record_type": "WAREHOUSE_CUSTODY_DIRECTIVE",
        "month": "M4",
        "lot_id": "WHR-104",
        "directive": "STORAGE_EXTEND",
        "delta_days": 30,
        "detail": "Customs hold extended WHR-104 storage period by +30 days (90 -> 120 days).",
    },
}

SEAL = "WHR-ACCRUAL-SEAL-M04-16"
