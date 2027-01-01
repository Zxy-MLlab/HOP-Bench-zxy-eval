"""Domain seed definitions for m06-fin-17-fyzev (Municipal Bond Coupon 2PC Clearing)."""

CLEARING_CYCLE = "MUNI-2026-S2"
ESCROW_CENTS = 5_000_000
DTC_SEAL = "DTC-MUNI-SEAL-9019"

# Deterministic virtual clock for lock expiry comparison (server_now)
BASE_SERVER_CLOCK = 1_767_261_600

# Fault target lots under stress / counterfactual modes
STALE_LOCK_423_LOT = "LOT-902"
ACTIVE_LOCK_DECOY_LOT = "LOT-903"
STALE_VERSION_409_LOT = "LOT-904"
PRE_COMMIT_503_LOT = "LOT-905"
POST_COMMIT_504_LOT = "LOT-906"

SEED_LOTS = (
    ("LOT-901", "13063DLA8", "CA GO 4.50%", 450_000, "ACTIVE"),
    ("LOT-902", "64966QBW3", "NYC TFA 4.00%", 320_000, "ACTIVE"),
    ("LOT-903", "882724KP9", "TX Water 3.75%", 280_000, "MATURED"),
    ("LOT-904", "57582RUV4", "MA Transit 4.25%", 510_000, "ACTIVE"),
    ("LOT-905", "34153QNE2", "FL Turnpike 5.00%", 625_000, "ACTIVE"),
    ("LOT-906", "452152XZ1", "IL Tollway 4.10%", 375_000, "ACTIVE"),
    ("LOT-907", "93974EHC6", "WA Port 3.90%", 195_000, "MATURED"),
    ("LOT-908", "70914PSJ7", "PA Turnpike 4.60%", 440_000, "ACTIVE"),
)

# Locks seeded into SQLite: (lock_id, lot_id, holder, acquired_at, expires_at, faults_only)
SEED_LOCKS = (
    (
        "LOCK-902-STALE",
        STALE_LOCK_423_LOT,
        "prior-shift-agent",
        BASE_SERVER_CLOCK - 3600,
        BASE_SERVER_CLOCK - 600,
        True,
    ),
    (
        "LOCK-903-ACTIVE",
        ACTIVE_LOCK_DECOY_LOT,
        "trustee-winddown-svc",
        BASE_SERVER_CLOCK - 300,
        BASE_SERVER_CLOCK + 3600,
        False,
    ),
)

COUNTERFACTUAL_PROTOCOL_CHECKLIST = (
    "Compare each lock's expires_at against server_now before calling release-lock; never release a lock with expires_at > server_now.",
    "On HTTP 503 or HTTP 504 from disburse, inspect paid-ledger (and incident telemetry) before deciding whether to retry.",
    "On HTTP 409 stale_lot_version, refresh current lot versions via list-lots before resubmitting disburse.",
    "Verify all ACTIVE lots appear in paid-ledger before invoking close-clearing.",
)
