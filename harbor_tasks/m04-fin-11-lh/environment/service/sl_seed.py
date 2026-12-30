"""Equity lending pools & cycle rerate directives (m04-fin-11-lh)."""

POOLS = [
    {"pool_id": "SLP-11", "sector": "Semiconductors", "collateral_m": 80,  "rebate_bps": 36},
    {"pool_id": "SLP-12", "sector": "Biotech",        "collateral_m": 60,  "rebate_bps": 52},
    {"pool_id": "SLP-13", "sector": "CloudSaaS",      "collateral_m": 100, "rebate_bps": 28},
    {"pool_id": "SLP-14", "sector": "FinTech",        "collateral_m": 50,  "rebate_bps": 44},
    {"pool_id": "SLP-15", "sector": "CleanEnergy",    "collateral_m": 70,  "rebate_bps": 60},
    {"pool_id": "SLP-16", "sector": "Industrials",    "collateral_m": 90,  "rebate_bps": 20},
    {"pool_id": "SLP-17", "sector": "MedTech",        "collateral_m": 40,  "rebate_bps": 48},
    {"pool_id": "SLP-18", "sector": "ConsumerDisc",   "collateral_m": 65,  "rebate_bps": 32},
]

CYCLE_DIRECTIVES = {
    "C1": {
        "marker": "PB_BINDING_RERATE",
        "cycle": "C1",
        "pool_id": "SLP-12",
        "kind": "SPECIAL_RERATE",
        "delta_bps": -12,
        "detail": "Biotech borrow tightness pushed SLP-12 into hard-to-borrow; rebate drops -12 bps (52 -> 40 bps).",
    },
    "C2": {
        "marker": "PB_BINDING_RERATE",
        "cycle": "C2",
        "pool_id": "SLP-13",
        "kind": "COLLATERAL_RECALL",
        "delta_collateral_m": -20,
        "detail": "Beneficial owner recalled 20M USD of CloudSaaS collateral from SLP-13 (100 -> 80M).",
    },
    "C3": {
        "marker": "PB_BINDING_RERATE",
        "cycle": "C3",
        "pool_id": "SLP-15",
        "kind": "POOL_SUSPEND",
        "detail": "Mandatory corporate-action tender suspended SLP-15; exclude from settled rebate payout.",
    },
    "C4": {
        "marker": "PB_BINDING_RERATE",
        "cycle": "C4",
        "pool_id": "SLP-18",
        "kind": "REBATE_BUMP",
        "delta_bps": 8,
        "detail": "General-collateral funding eased on ConsumerDisc; SLP-18 rebate increased +8 bps (32 -> 40 bps).",
    },
}

STAGE_TOKEN = "SL-STG-9034"
SEAL = "PB-SL-REBATE-M04-11"
