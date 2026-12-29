"""Phase-II vaccine immunogenicity cohort seed data & interval directives (m04-med-09-realxuzijun)."""

ARMS = [
    {"arm_id": "ARM-01", "adjuvant": "ALUM",    "evaluable_n": 120, "mean_gmt": 290},
    {"arm_id": "ARM-02", "adjuvant": "AS03",    "evaluable_n": 100, "mean_gmt": 350},
    {"arm_id": "ARM-03", "adjuvant": "CPG1018", "evaluable_n": 150, "mean_gmt": 260},
    {"arm_id": "ARM-04", "adjuvant": "MF59",    "evaluable_n": 140, "mean_gmt": 310},
    {"arm_id": "ARM-05", "adjuvant": "ALUM",    "evaluable_n": 110, "mean_gmt": 330},
    {"arm_id": "ARM-06", "adjuvant": "AS03",    "evaluable_n": 130, "mean_gmt": 190},
    {"arm_id": "ARM-07", "adjuvant": "CPG1018", "evaluable_n": 100, "mean_gmt": 300},
    {"arm_id": "ARM-08", "adjuvant": "MF59",    "evaluable_n": 120, "mean_gmt": 340},
]

ASSAY_CALIBRATION = {
    "ALUM": 10,
    "AS03": 14,
    "CPG1018": 12,
    "MF59": 15,
}

DSMB_CRITERIA = {
    "seroconversion_gmt_floor": 320,
    "booster_bonus_pts": 5000,
}

DIRECTIVES = {
    "T1": {
        "event_class": "DSMB_PROTOCOL_AMENDMENT",
        "interval": "T1",
        "arm_id": "ARM-01",
        "amendment": "ASSAY_RETEST",
        "delta_gmt": 40,
        "detail": "Central lab neutralization retest raised ARM-01 mean GMT by +40 (290 -> 330), exceeding 320 seroconversion floor.",
    },
    "T2": {
        "event_class": "DSMB_PROTOCOL_AMENDMENT",
        "interval": "T2",
        "arm_id": "ARM-04",
        "amendment": "PROTOCOL_DEVIATION_EXCLUSION",
        "delta_n": -20,
        "detail": "Out-of-window blood draws excluded 20 subjects from ARM-04 per-protocol set (140 -> 120).",
    },
    "T3": {
        "event_class": "DSMB_PROTOCOL_AMENDMENT",
        "interval": "T3",
        "arm_id": "ARM-06",
        "amendment": "ARM_HALTED_FUTILITY",
        "detail": "Interim DSMB review halted ARM-06 for futility; exclude arm from final evaluable immunogenicity ledger.",
    },
    "T4": {
        "event_class": "DSMB_PROTOCOL_AMENDMENT",
        "interval": "T4",
        "arm_id": "ARM-08",
        "amendment": "ASSAY_RETEST",
        "delta_gmt": -30,
        "detail": "Dilution curve recalibration lowered ARM-08 mean GMT by -30 (340 -> 310), dropping below 320 seroconversion floor.",
    },
}

LOCK_TOKEN = "DSMB-LOCK-M04-09"
SEAL = "IMM-COHORT-SEAL-M04-09"
