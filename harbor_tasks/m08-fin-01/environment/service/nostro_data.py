"""Three-shift Treasury Nostro account ledger seed data (m08-fin-01)."""

OPENING_BALANCES_USD = {
    "NOSTRO-USD-01": 1250000,
    "NOSTRO-USD-02": 840000,
    "NOSTRO-EUR-01": 960000,
    "NOSTRO-EUR-02": 620000,
    "NOSTRO-GBP-01": 710000,
    "NOSTRO-JPY-01": 530000,
    "NOSTRO-CHF-01": 490000,
    "NOSTRO-SGD-01": 380000,
}

SHIFT_EVENTS = {
    "TOKYO": [
        {"evt": "TYO-01", "acct": "NOSTRO-JPY-01", "delta_usd": 85000,  "kind": "SETTLED"},
        {"evt": "TYO-02", "acct": "NOSTRO-SGD-01", "delta_usd": -42000, "kind": "SETTLED"},
        {"evt": "TYO-03", "acct": "NOSTRO-USD-01", "delta_usd": 110000, "kind": "SETTLED"},
        {"evt": "TYO-04", "acct": "NOSTRO-EUR-02", "delta_usd": -30000, "kind": "PENDING_IGNORED"},
    ],
    "LONDON": [
        {"evt": "LDN-01", "acct": "NOSTRO-EUR-01", "delta_usd": -95000, "kind": "SETTLED"},
        {"evt": "LDN-02", "acct": "NOSTRO-GBP-01", "delta_usd": 64000,  "kind": "SETTLED"},
        {"evt": "LDN-03", "acct": "NOSTRO-CHF-01", "delta_usd": -28000, "kind": "SETTLED"},
        {"evt": "LDN-04", "acct": "NOSTRO-JPY-01", "delta_usd": -15000, "kind": "VALUE_DATE_BREAK_REVERSAL"},
        {"evt": "LDN-05", "acct": "NOSTRO-USD-02", "delta_usd": 50000,  "kind": "PENDING_IGNORED"},
    ],
    "NEW_YORK": [
        {"evt": "NYC-01", "acct": "NOSTRO-USD-01", "delta_usd": -145000, "kind": "SETTLED"},
        {"evt": "NYC-02", "acct": "NOSTRO-USD-02", "delta_usd": 72000,   "kind": "SETTLED"},
        {"evt": "NYC-03", "acct": "NOSTRO-EUR-02", "delta_usd": 41000,   "kind": "SETTLED"},
        {"evt": "NYC-04", "acct": "NOSTRO-SGD-01", "delta_usd": 12000,   "kind": "VALUE_DATE_BREAK_REVERSAL"},
    ],
}

FINAL_SEAL = "NOSTRO-EOD-M08-01"
