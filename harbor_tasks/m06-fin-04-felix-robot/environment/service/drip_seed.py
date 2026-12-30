"""Seed data for m06-fin-04-felix-robot (Equity DRIP 2PC Settlement)."""

TICKER = "ACME"
NAV_USD = 50.0
ATTESTATION = "DRIP-ATT-Q4-9017"

PRE_COMMIT_503_ACCOUNT = "SH-404"
POST_COMMIT_504_ACCOUNT = "SH-407"

HOLDERS = [
    {"account_id": "SH-401", "holder_name": "Vanguard Custody A", "dividend_usd": 1250.0, "status": "ELIGIBLE"},
    {"account_id": "SH-402", "holder_name": "Meridian Endowment", "dividend_usd": 3125.0, "status": "ELIGIBLE"},
    {"account_id": "SH-403", "holder_name": "Horizon Family Trust", "dividend_usd": 875.0, "status": "TAX_HOLD"},
    {"account_id": "SH-404", "holder_name": "Solstice Pension Pool", "dividend_usd": 2400.0, "status": "ELIGIBLE"},
    {"account_id": "SH-405", "holder_name": "Crestview Capital LLC", "dividend_usd": 1650.0, "status": "ELIGIBLE"},
    {"account_id": "SH-406", "holder_name": "Northstar Mutual", "dividend_usd": 950.0, "status": "TAX_HOLD"},
    {"account_id": "SH-407", "holder_name": "Redwoods Retirement", "dividend_usd": 2750.0, "status": "ELIGIBLE"},
    {"account_id": "SH-408", "holder_name": "Alpine Advisors LP", "dividend_usd": 1825.0, "status": "ELIGIBLE"},
]
