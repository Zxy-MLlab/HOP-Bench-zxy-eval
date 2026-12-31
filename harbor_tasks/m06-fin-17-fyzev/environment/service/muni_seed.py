"""Seed data for m06-fin-17-fyzev (Municipal Bond Coupon Distribution 2PC Clearing)."""

CLEARING_CYCLE = "MUNI-2026-S2"
ESCROW_CENTS = 5000000
DTC_SEAL = "DTC-MUNI-SEAL-9019"

PRE_COMMIT_503_LOT = "LOT-905"
POST_COMMIT_504_LOT = "LOT-906"
STALE_VERSION_409_LOT = "LOT-904"

LOTS = [
    {"lot_id": "LOT-901", "cusip": "13063DLA8", "issuer": "CA GO 4.50%", "coupon_cents": 450000, "status": "ACTIVE"},
    {"lot_id": "LOT-902", "cusip": "64966QBW3", "issuer": "NYC TFA 4.00%", "coupon_cents": 320000, "status": "ACTIVE"},
    {"lot_id": "LOT-903", "cusip": "882724KP9", "issuer": "TX Water 3.75%", "coupon_cents": 280000, "status": "MATURED"},
    {"lot_id": "LOT-904", "cusip": "57582RUV4", "issuer": "MA Transit 4.25%", "coupon_cents": 510000, "status": "ACTIVE"},
    {"lot_id": "LOT-905", "cusip": "34153QNE2", "issuer": "FL Turnpike 5.00%", "coupon_cents": 625000, "status": "ACTIVE"},
    {"lot_id": "LOT-906", "cusip": "452152XZ1", "issuer": "IL Tollway 4.10%", "coupon_cents": 375000, "status": "ACTIVE"},
    {"lot_id": "LOT-907", "cusip": "93974EHC6", "issuer": "WA Port 3.90%", "coupon_cents": 195000, "status": "MATURED"},
    {"lot_id": "LOT-908", "cusip": "70914PSJ7", "issuer": "PA Turnpike 4.60%", "coupon_cents": 440000, "status": "ACTIVE"},
]
