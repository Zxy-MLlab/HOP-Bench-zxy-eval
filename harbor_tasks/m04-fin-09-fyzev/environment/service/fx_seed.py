"""Institutional FX swap rollover seed data & quarterly directives (m04-fin-09-fyzev)."""

DESKS = [
    {"desk_id": "FXD-01", "pair": "EUR/USD", "notional_m": 120, "rollover_bps": 14},
    {"desk_id": "FXD-02", "pair": "USD/JPY", "notional_m": 95,  "rollover_bps": 22},
    {"desk_id": "FXD-03", "pair": "GBP/USD", "notional_m": 80,  "rollover_bps": 18},
    {"desk_id": "FXD-04", "pair": "USD/CHF", "notional_m": 110, "rollover_bps": 12},
    {"desk_id": "FXD-05", "pair": "AUD/USD", "notional_m": 70,  "rollover_bps": 16},
    {"desk_id": "FXD-06", "pair": "USD/CAD", "notional_m": 90,  "rollover_bps": 15},
    {"desk_id": "FXD-07", "pair": "EUR/GBP", "notional_m": 60,  "rollover_bps": 20},
    {"desk_id": "FXD-08", "pair": "USD/SGD", "notional_m": 85,  "rollover_bps": 10},
]

POLICY = {
    "basis_multiplier_usd": 100,
    "surcharge_threshold_m": 100,
    "liquidity_surcharge_usd": 5000,
}

DIRECTIVES = {
    "Q1": {
        "event_class": "BINDING_TREASURY_DIRECTIVE",
        "quarter": "Q1",
        "desk_id": "FXD-01",
        "action": "SPREAD_REPRICE",
        "delta_bps": 4,
        "detail": "ECB cross-currency basis widened; reprice FXD-01 rollover spread by +4 bps (14 -> 18 bps).",
    },
    "Q2": {
        "event_class": "BINDING_TREASURY_DIRECTIVE",
        "quarter": "Q2",
        "desk_id": "FXD-04",
        "action": "NOTIONAL_TRIM",
        "delta_notional_m": -20,
        "detail": "SNB funding committee reduced FXD-04 notional by 20M USD (110 -> 90M), below liquidity surcharge threshold.",
    },
    "Q3": {
        "event_class": "BINDING_TREASURY_DIRECTIVE",
        "quarter": "Q3",
        "desk_id": "FXD-06",
        "action": "DESK_FREEZE",
        "detail": "Counterparty CLS settlement suspension froze FXD-06; exclude from active rollover cost pool.",
    },
    "Q4": {
        "event_class": "BINDING_TREASURY_DIRECTIVE",
        "quarter": "Q4",
        "desk_id": "FXD-02",
        "action": "NOTIONAL_EXPAND",
        "delta_notional_m": 15,
        "detail": "Year-end JPY turn liquidity demand expanded FXD-02 notional by +15M USD (95 -> 110M), triggering surcharge.",
    },
}

SEAL = "FX-SWAP-ROLL-M04-09"
