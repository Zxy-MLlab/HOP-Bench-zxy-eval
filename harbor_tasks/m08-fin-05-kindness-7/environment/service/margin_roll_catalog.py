"""Domain dataset for Multi-Session Derivatives Margin Call Rollover (m08-fin-05-kindness-7)."""

TASK_ID = "m08-fin-05-kindness-7"
SESSIONS = ["ASIA", "LONDON", "NY"]

APPLICABLE_EVENT_TYPES = {
    "VM_CALL_POSTED",
    "COLLATERAL_HAIRCUT_ADJ",
    "SUBSTITUTION_RELEASE",
}

OPENING_MARGIN_USD = {
    "CP_AURORA_CAP": 4200000,
    "CP_BOREAL_MACRO": 3150000,
    "CP_CITADEL_RATES": 5800000,
    "CP_DANUBE_VOL": 2600000,
    "CP_ELBE_CREDIT": 4900000,
    "CP_FJORD_QUANT": 3700000,
    "CP_GALENA_FX": 2950000,
    "CP_HELIO_SWAP": 6100000,
}

IM_FLOOR_USD = {
    "CP_AURORA_CAP": 4000000,
    "CP_BOREAL_MACRO": 3200000,
    "CP_CITADEL_RATES": 5500000,
    "CP_DANUBE_VOL": 2750000,
    "CP_ELBE_CREDIT": 4800000,
    "CP_FJORD_QUANT": 3600000,
    "CP_GALENA_FX": 3000000,
    "CP_HELIO_SWAP": 5900000,
}

SESSION_EVENTS = {
    "ASIA": [
        {"event_id": "EV-AS-01", "account": "CP_AURORA_CAP", "event_type": "VM_CALL_POSTED", "delta_usd": 350000, "desk": "Tokyo Rates"},
        {"event_id": "EV-AS-02", "account": "CP_BOREAL_MACRO", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -120000, "desk": "JGB Collateral"},
        {"event_id": "EV-AS-03", "account": "CP_CITADEL_RATES", "event_type": "DISPUTED_HOLD", "delta_usd": 500000, "desk": "HK Swaps"},
        {"event_id": "EV-AS-04", "account": "CP_DANUBE_VOL", "event_type": "VM_CALL_POSTED", "delta_usd": 180000, "desk": "SGX Vol"},
        {"event_id": "EV-AS-05", "account": "CP_ELBE_CREDIT", "event_type": "SUBSTITUTION_RELEASE", "delta_usd": -240000, "desk": "APAC Credit"},
        {"event_id": "EV-AS-06", "account": "CP_FJORD_QUANT", "event_type": "INDICATIVE_QUOTE", "delta_usd": -90000, "desk": "Tokyo Quant"},
        {"event_id": "EV-AS-07", "account": "CP_GALENA_FX", "event_type": "VM_CALL_POSTED", "delta_usd": 140000, "desk": "SGX FX"},
        {"event_id": "EV-AS-08", "account": "CP_HELIO_SWAP", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -160000, "desk": "Sydney IRS"},
    ],
    "LONDON": [
        {"event_id": "EV-LN-01", "account": "CP_AURORA_CAP", "event_type": "SUBSTITUTION_RELEASE", "delta_usd": -200000, "desk": "LCH Collateral"},
        {"event_id": "EV-LN-02", "account": "CP_BOREAL_MACRO", "event_type": "VM_CALL_POSTED", "delta_usd": 250000, "desk": "LDN Macro"},
        {"event_id": "EV-LN-03", "account": "CP_CITADEL_RATES", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -310000, "desk": "Eurex Bunds"},
        {"event_id": "EV-LN-04", "account": "CP_DANUBE_VOL", "event_type": "DISPUTED_HOLD", "delta_usd": -150000, "desk": "LDN Vol"},
        {"event_id": "EV-LN-05", "account": "CP_ELBE_CREDIT", "event_type": "VM_CALL_POSTED", "delta_usd": 420000, "desk": "ICE Europe"},
        {"event_id": "EV-LN-06", "account": "CP_FJORD_QUANT", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -190000, "desk": "Nordic Repo"},
        {"event_id": "EV-LN-07", "account": "CP_GALENA_FX", "event_type": "INDICATIVE_QUOTE", "delta_usd": 85000, "desk": "LDN NDF"},
        {"event_id": "EV-LN-08", "account": "CP_HELIO_SWAP", "event_type": "VM_CALL_POSTED", "delta_usd": 210000, "desk": "LCH SwapClear"},
    ],
    "NY": [
        {"event_id": "EV-NY-01", "account": "CP_AURORA_CAP", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -150000, "desk": "UST Treasury"},
        {"event_id": "EV-NY-02", "account": "CP_BOREAL_MACRO", "event_type": "SUBSTITUTION_RELEASE", "delta_usd": -140000, "desk": "CME Clearing"},
        {"event_id": "EV-NY-03", "account": "CP_CITADEL_RATES", "event_type": "VM_CALL_POSTED", "delta_usd": 260000, "desk": "NY Rates"},
        {"event_id": "EV-NY-04", "account": "CP_DANUBE_VOL", "event_type": "COLLATERAL_HAIRCUT_ADJ", "delta_usd": -110000, "desk": "OCC Equity"},
        {"event_id": "EV-NY-05", "account": "CP_ELBE_CREDIT", "event_type": "DISPUTED_HOLD", "delta_usd": -300000, "desk": "ICE Clear Credit"},
        {"event_id": "EV-NY-06", "account": "CP_FJORD_QUANT", "event_type": "VM_CALL_POSTED", "delta_usd": 40000, "desk": "NY Prime"},
        {"event_id": "EV-NY-07", "account": "CP_GALENA_FX", "event_type": "SUBSTITUTION_RELEASE", "delta_usd": -130000, "desk": "NY FX Options"},
        {"event_id": "EV-NY-08", "account": "CP_HELIO_SWAP", "event_type": "INDICATIVE_QUOTE", "delta_usd": 125000, "desk": "NY Swaps"},
    ],
}

ROLLOVER_SEAL = "MROLL-NY-2026-9A7E4C"
