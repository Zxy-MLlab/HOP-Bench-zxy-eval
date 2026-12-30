"""External managers & MFN fee-rebate directives (m04-fin-12-lh)."""

MANAGERS = [
    {"manager_id": "MGR-01", "mandate": "GlobalMacro",   "aum_m": 400, "rebate_bps": 12, "clawback_usd": 0},
    {"manager_id": "MGR-02", "mandate": "EMCredit",      "aum_m": 250, "rebate_bps": 18, "clawback_usd": 0},
    {"manager_id": "MGR-03", "mandate": "InfraDebt",     "aum_m": 320, "rebate_bps": 15, "clawback_usd": 0},
    {"manager_id": "MGR-04", "mandate": "QuantEquity",   "aum_m": 500, "rebate_bps": 10, "clawback_usd": 0},
    {"manager_id": "MGR-05", "mandate": "PrivateCredit", "aum_m": 200, "rebate_bps": 22, "clawback_usd": 0},
    {"manager_id": "MGR-06", "mandate": "RealAssets",    "aum_m": 350, "rebate_bps": 14, "clawback_usd": 0},
    {"manager_id": "MGR-07", "mandate": "Distressed",    "aum_m": 180, "rebate_bps": 25, "clawback_usd": 0},
    {"manager_id": "MGR-08", "mandate": "CoreFixedInc",  "aum_m": 450, "rebate_bps": 8,  "clawback_usd": 0},
]

PERIOD_DIRECTIVES = {
    "P1": {
        "classification": "SWF_BINDING_MFN",
        "period": "P1",
        "manager_id": "MGR-01",
        "directive": "MFN_STEPUP",
        "delta_bps": 3,
        "detail": "Side-letter MFN audit triggered +3 bps rebate step-up on MGR-01 (12 -> 15 bps).",
    },
    "P2": {
        "classification": "SWF_BINDING_MFN",
        "period": "P2",
        "manager_id": "MGR-04",
        "directive": "AUM_REDEMPTION",
        "delta_aum_m": -100,
        "detail": "Strategic rebalancing redeemed 100M USD from MGR-04 QuantEquity mandate (500 -> 400M).",
    },
    "P3": {
        "classification": "SWF_BINDING_MFN",
        "period": "P3",
        "manager_id": "MGR-07",
        "directive": "MANDATE_TERMINATED",
        "detail": "Investment committee terminated MGR-07 Distressed mandate for guideline breach; exclude from rebates.",
    },
    "P4": {
        "classification": "SWF_BINDING_MFN",
        "period": "P4",
        "manager_id": "MGR-02",
        "directive": "CLAWBACK_ASSESS",
        "clawback_usd": 25000,
        "detail": "Prior-year soft-dollar reconciliation assessed a 25000 USD clawback deduction on MGR-02.",
    },
}

TICKET = "SWF-HURDLE-9035"
SEAL = "SWF-MFN-AUDIT-M04-12"
