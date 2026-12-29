"""Clearinghouse accounts, haircuts & intraday window directives (m04-fin-13-realxuzijun)."""

ACCOUNTS = [
    {"account_id": "CLR-801", "tier": "Tier1", "initial_margin_k": 12000, "posted_collateral_k": 15000, "asset_class": "UST"},
    {"account_id": "CLR-802", "tier": "Tier1", "initial_margin_k": 9000,  "posted_collateral_k": 11000, "asset_class": "CORP"},
    {"account_id": "CLR-803", "tier": "Tier2", "initial_margin_k": 8000,  "posted_collateral_k": 10000, "asset_class": "EQUITY"},
    {"account_id": "CLR-804", "tier": "Tier1", "initial_margin_k": 14000, "posted_collateral_k": 16000, "asset_class": "UST"},
    {"account_id": "CLR-805", "tier": "Tier2", "initial_margin_k": 7000,  "posted_collateral_k": 9000,  "asset_class": "CORP"},
    {"account_id": "CLR-806", "tier": "Tier2", "initial_margin_k": 6500,  "posted_collateral_k": 8000,  "asset_class": "EQUITY"},
    {"account_id": "CLR-807", "tier": "Tier1", "initial_margin_k": 11000, "posted_collateral_k": 13000, "asset_class": "UST"},
    {"account_id": "CLR-808", "tier": "Tier2", "initial_margin_k": 5500,  "posted_collateral_k": 7000,  "asset_class": "CORP"},
]

HAIRCUTS = {
    "UST": 2,
    "CORP": 8,
    "EQUITY": 15,
}

WINDOW_DIRECTIVES = {
    "W1": {
        "signal": "CLEARING_BINDING_CALL",
        "window": "W1",
        "account_id": "CLR-801",
        "event": "IM_ADDON",
        "delta_im_k": 1500,
        "detail": "Treasury futures volatility spike added +1500k initial margin add-on to CLR-801 (12000 -> 13500k).",
    },
    "W2": {
        "signal": "CLEARING_BINDING_CALL",
        "window": "W2",
        "account_id": "CLR-803",
        "event": "COLLATERAL_TOPUP",
        "delta_collateral_k": 2000,
        "detail": "Member CLR-803 wired +2000k additional equity collateral (10000 -> 12000k).",
    },
    "W3": {
        "signal": "CLEARING_BINDING_CALL",
        "window": "W3",
        "account_id": "CLR-806",
        "event": "DEFAULT_LIQUIDATION",
        "detail": "CLR-806 failed variation-margin settlement and entered default waterfall; exclude from active buffer.",
    },
    "W4": {
        "signal": "CLEARING_BINDING_CALL",
        "window": "W4",
        "account_id": "CLR-805",
        "event": "IM_ADDON",
        "delta_im_k": 1800,
        "detail": "Late-session credit spread shock added +1800k initial margin add-on to CLR-805 (7000 -> 8800k, creating shortfall).",
    },
}

CHECK_ID = "IMB-CHK-9036"
SEAL = "CCP-IMB-M04-13"
