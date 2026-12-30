"""Corporate bond register and quarterly trustee action events (m04-fin-02)."""

BONDS = [
    {"cusip": "BOND-201", "issuer": "Atlas Grid Corp",     "face_usd": 2000000, "coupon_bps": 450},
    {"cusip": "BOND-202", "issuer": "Meridian Rail",       "face_usd": 1500000, "coupon_bps": 520},
    {"cusip": "BOND-203", "issuer": "Helios Materials",    "face_usd": 1800000, "coupon_bps": 600},
    {"cusip": "BOND-204", "issuer": "Vanguard Retail",     "face_usd": 1200000, "coupon_bps": 710},
    {"cusip": "BOND-205", "issuer": "Nordic Maritime",     "face_usd": 2400000, "coupon_bps": 400},
    {"cusip": "BOND-206", "issuer": "Sierra Telecom",      "face_usd": 1600000, "coupon_bps": 550},
    {"cusip": "BOND-207", "issuer": "Pacific BioLabs",     "face_usd": 1000000, "coupon_bps": 480},
    {"cusip": "BOND-208", "issuer": "Cobalt Logistics",    "face_usd": 2200000, "coupon_bps": 500},
]

QUARTER_ACTIONS = {
    "Q1": {"tag": "BINDING_ACTION", "cusip": "BOND-203", "action": "COUPON_STEP", "delta_bps": 50, "note": "Rating downgrade covenant triggered: BOND-203 coupon steps up +50 bps."},
    "Q2": {"tag": "BINDING_ACTION", "cusip": "BOND-206", "action": "PARTIAL_CALL", "delta_face_usd": -400000, "note": "Issuer exercised partial call on BOND-206 reducing face value by 400000 USD."},
    "Q3": {"tag": "BINDING_ACTION", "cusip": "BOND-204", "action": "DEFAULT_SUSPEND", "note": "Trustee declared payment default on BOND-204; suspend coupon accrual."},
    "Q4": {"tag": "BINDING_ACTION", "cusip": "BOND-201", "action": "COUPON_STEP", "delta_bps": -25, "note": "Sustainability KPI verified: BOND-201 coupon steps down -25 bps."},
}

CYCLE_SEAL = "BOND-ACCRUAL-M04-02"
