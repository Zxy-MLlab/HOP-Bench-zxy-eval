"""Structured-note catalog, FX fixes & batch reset directives (m04-fin-10-fyzev)."""

NOTES = [
    {"note_id": "SN-401", "ccy": "EUR", "principal_k": 5000,   "coupon_bps": 420},
    {"note_id": "SN-402", "ccy": "GBP", "principal_k": 4000,   "coupon_bps": 480},
    {"note_id": "SN-403", "ccy": "JPY", "principal_k": 600000, "coupon_bps": 150},
    {"note_id": "SN-404", "ccy": "CHF", "principal_k": 3000,   "coupon_bps": 240},
    {"note_id": "SN-405", "ccy": "USD", "principal_k": 7500,   "coupon_bps": 500},
    {"note_id": "SN-406", "ccy": "EUR", "principal_k": 4500,   "coupon_bps": 380},
    {"note_id": "SN-407", "ccy": "GBP", "principal_k": 3500,   "coupon_bps": 440},
    {"note_id": "SN-408", "ccy": "USD", "principal_k": 6000,   "coupon_bps": 460},
]

FX_FIXES = {
    "USD": 1000,
    "EUR": 1100,
    "GBP": 1250,
    "CHF": 1150,
    "JPY": 7,
}

BATCH_DIRECTIVES = {
    "B1": {
        "record_type": "COUPON_RESET_DIRECTIVE",
        "batch": "B1",
        "note_id": "SN-401",
        "rule": "STEP_UP",
        "delta_bps": 60,
        "detail": "Euribor 6M observation breached upper corridor; SN-401 coupon steps up by +60 bps (420 -> 480 bps).",
    },
    "B2": {
        "record_type": "COUPON_RESET_DIRECTIVE",
        "batch": "B2",
        "note_id": "SN-403",
        "rule": "BARRIER_KNOCKOUT",
        "detail": "Nikkei-linked autocall barrier triggered on SN-403; note knocked out and excluded from active coupon schedule.",
    },
    "B3": {
        "record_type": "COUPON_RESET_DIRECTIVE",
        "batch": "B3",
        "note_id": "SN-405",
        "rule": "PRINCIPAL_AMORTIZE",
        "delta_principal_k": -1500,
        "detail": "Scheduled partial redemption amortized SN-405 principal by -1500k USD (7500 -> 6000k).",
    },
    "B4": {
        "record_type": "COUPON_RESET_DIRECTIVE",
        "batch": "B4",
        "note_id": "SN-407",
        "rule": "STEP_DOWN",
        "delta_bps": -40,
        "detail": "SONIA range-accrual reset reduced SN-407 coupon by -40 bps (440 -> 400 bps).",
    },
}

SEAL = "SN-COUPON-M04-10"
