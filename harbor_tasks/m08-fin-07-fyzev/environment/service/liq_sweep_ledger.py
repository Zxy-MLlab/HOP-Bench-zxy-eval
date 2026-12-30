"""Domain dataset for Cross-Shift Clearinghouse Liquidity Sweep (m08-fin-07-fyzev)."""

TASK_ID = "m08-fin-07-fyzev"
WINDOWS = ["MORNING", "MIDDAY", "EOD"]

APPLICABLE_INSTRUCTION_TYPES = {
    "RTGS_INFLOW",
    "SWEEP_OUTFLOW",
    "REPO_TOPUP",
}

OPENING_LIQUIDITY_USD = {
    "SB_ALPINE_TARGET": 12500000,
    "SB_MERIDIAN_TRUST": 18400000,
    "SB_NORDIC_GIRO": 9600000,
    "SB_PACIFIC_SETTLE": 15200000,
    "SB_RHEIN_ZAHLUNG": 14100000,
    "SB_SOLARIS_RESERVE": 11800000,
    "SB_THAMES_CHAPS": 21000000,
    "SB_VERITAS_CLEARING": 16300000,
}

TARGET_BUFFER_USD = {
    "SB_ALPINE_TARGET": 12000000,
    "SB_MERIDIAN_TRUST": 18000000,
    "SB_NORDIC_GIRO": 10000000,
    "SB_PACIFIC_SETTLE": 15000000,
    "SB_RHEIN_ZAHLUNG": 14500000,
    "SB_SOLARIS_RESERVE": 11500000,
    "SB_THAMES_CHAPS": 20000000,
    "SB_VERITAS_CLEARING": 16500000,
}

WINDOW_INSTRUCTIONS = {
    "MORNING": [
        {"instr_id": "SW-AM-01", "bank": "SB_ALPINE_TARGET", "instruction_type": "RTGS_INFLOW", "delta_usd": 750000, "rail": "TARGET2"},
        {"instr_id": "SW-AM-02", "bank": "SB_MERIDIAN_TRUST", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -920000, "rail": "CHIPS"},
        {"instr_id": "SW-AM-03", "bank": "SB_NORDIC_GIRO", "instruction_type": "REPO_TOPUP", "delta_usd": 600000, "rail": "RIX"},
        {"instr_id": "SW-AM-04", "bank": "SB_PACIFIC_SETTLE", "instruction_type": "QUEUED_UNSETTLED", "delta_usd": -1100000, "rail": "BOJ-NET"},
        {"instr_id": "SW-AM-05", "bank": "SB_RHEIN_ZAHLUNG", "instruction_type": "RTGS_INFLOW", "delta_usd": 480000, "rail": "TARGET2"},
        {"instr_id": "SW-AM-06", "bank": "SB_SOLARIS_RESERVE", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -550000, "rail": "Fedwire"},
        {"instr_id": "SW-AM-07", "bank": "SB_THAMES_CHAPS", "instruction_type": "RECALLED_INSTRUCTION", "delta_usd": 800000, "rail": "CHAPS"},
        {"instr_id": "SW-AM-08", "bank": "SB_VERITAS_CLEARING", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -410000, "rail": "Fedwire"},
    ],
    "MIDDAY": [
        {"instr_id": "SW-MD-01", "bank": "SB_ALPINE_TARGET", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -640000, "rail": "TARGET2"},
        {"instr_id": "SW-MD-02", "bank": "SB_MERIDIAN_TRUST", "instruction_type": "REPO_TOPUP", "delta_usd": 1150000, "rail": "Fedwire"},
        {"instr_id": "SW-MD-03", "bank": "SB_NORDIC_GIRO", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -450000, "rail": "RIX"},
        {"instr_id": "SW-MD-04", "bank": "SB_PACIFIC_SETTLE", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -820000, "rail": "CHIPS"},
        {"instr_id": "SW-MD-05", "bank": "SB_RHEIN_ZAHLUNG", "instruction_type": "QUEUED_UNSETTLED", "delta_usd": 500000, "rail": "TARGET2"},
        {"instr_id": "SW-MD-06", "bank": "SB_SOLARIS_RESERVE", "instruction_type": "RTGS_INFLOW", "delta_usd": 680000, "rail": "Fedwire"},
        {"instr_id": "SW-MD-07", "bank": "SB_THAMES_CHAPS", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -1400000, "rail": "CHAPS"},
        {"instr_id": "SW-MD-08", "bank": "SB_VERITAS_CLEARING", "instruction_type": "REPO_TOPUP", "delta_usd": 720000, "rail": "Fedwire"},
    ],
    "EOD": [
        {"instr_id": "SW-ED-01", "bank": "SB_ALPINE_TARGET", "instruction_type": "RECALLED_INSTRUCTION", "delta_usd": -300000, "rail": "TARGET2"},
        {"instr_id": "SW-ED-02", "bank": "SB_MERIDIAN_TRUST", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -380000, "rail": "CHIPS"},
        {"instr_id": "SW-ED-03", "bank": "SB_NORDIC_GIRO", "instruction_type": "RTGS_INFLOW", "delta_usd": 190000, "rail": "RIX"},
        {"instr_id": "SW-ED-04", "bank": "SB_PACIFIC_SETTLE", "instruction_type": "REPO_TOPUP", "delta_usd": 420000, "rail": "Fedwire"},
        {"instr_id": "SW-ED-05", "bank": "SB_RHEIN_ZAHLUNG", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -330000, "rail": "TARGET2"},
        {"instr_id": "SW-ED-06", "bank": "SB_SOLARIS_RESERVE", "instruction_type": "QUEUED_UNSETTLED", "delta_usd": -250000, "rail": "Fedwire"},
        {"instr_id": "SW-ED-07", "bank": "SB_THAMES_CHAPS", "instruction_type": "RTGS_INFLOW", "delta_usd": 750000, "rail": "CHAPS"},
        {"instr_id": "SW-ED-08", "bank": "SB_VERITAS_CLEARING", "instruction_type": "SWEEP_OUTFLOW", "delta_usd": -260000, "rail": "Fedwire"},
    ],
}

CLEARING_SEAL = "LIQSWEEP-EOD-2026-4F8B2D"
