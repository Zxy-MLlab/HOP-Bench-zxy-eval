"""Syndicate loan fee-split seed data & quarterly directives (m04-fin-15-fyzev)."""

TRANCHES = [
    {"tranche_id": "SYN-01", "borrower": "Apex Grid Holdings",    "commitment_m": 160, "arrangement_bps": 40, "lead_share_pct": 50},
    {"tranche_id": "SYN-02", "borrower": "Borealis Freight Corp", "commitment_m": 120, "arrangement_bps": 44, "lead_share_pct": 60},
    {"tranche_id": "SYN-03", "borrower": "Caspian Metals PLC",    "commitment_m": 140, "arrangement_bps": 50, "lead_share_pct": 40},
    {"tranche_id": "SYN-04", "borrower": "Delphic Fiber Partners","commitment_m": 100, "arrangement_bps": 35, "lead_share_pct": 50},
    {"tranche_id": "SYN-05", "borrower": "Echelon Solar Trust",   "commitment_m": 130, "arrangement_bps": 40, "lead_share_pct": 50},
    {"tranche_id": "SYN-06", "borrower": "Falcor Maritime Ltd",   "commitment_m": 180, "arrangement_bps": 30, "lead_share_pct": 60},
    {"tranche_id": "SYN-07", "borrower": "Granite Rail Ventures", "commitment_m": 110, "arrangement_bps": 45, "lead_share_pct": 50},
    {"tranche_id": "SYN-08", "borrower": "Helios Data Centers",   "commitment_m": 200, "arrangement_bps": 25, "lead_share_pct": 40},
]

FEE_SCHEDULE = {
    "bps_multiplier_usd": 100,
    "rebate_threshold_m": 150,
    "underwriting_rebate_usd": 12000,
}

CLAWBACK_RULES = {
    "clawback_rate_pct": 25,
    "prepayment_window_days": 90,
}

DIRECTIVES = {
    "Q1": {
        "event_class": "SYNDICATE_FEE_DIRECTIVE",
        "quarter": "Q1",
        "tranche_id": "SYN-02",
        "action": "FEE_STEP_UP",
        "delta_bps": 6,
        "detail": "Market-flex clause invoked on SYN-02; increase arrangement fee by +6 bps (44 -> 50 bps).",
    },
    "Q2": {
        "event_class": "SYNDICATE_FEE_DIRECTIVE",
        "quarter": "Q2",
        "tranche_id": "SYN-05",
        "action": "COMMITMENT_UPSIZE",
        "delta_commitment_m": 30,
        "detail": "Accordion facility exercised on SYN-05 (+30M USD, 130 -> 160M), crossing the 150M underwriting rebate threshold.",
    },
    "Q3": {
        "event_class": "SYNDICATE_FEE_DIRECTIVE",
        "quarter": "Q3",
        "tranche_id": "SYN-07",
        "action": "TRANCHE_WITHDRAWN",
        "detail": "Acquisition closing lapsed for SYN-07; tranche withdrawn from settled syndicate fee pool.",
    },
    "Q4": {
        "event_class": "SYNDICATE_FEE_DIRECTIVE",
        "quarter": "Q4",
        "tranche_id": "SYN-03",
        "action": "CLAWBACK_ASSESSMENT",
        "detail": "SYN-03 refinanced within 90-day prepayment window; apply 25% lead-arranger fee clawback.",
    },
}

SEAL = "SYN-FEE-SETTLE-M04-15"
