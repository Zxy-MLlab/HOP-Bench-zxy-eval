"""Multi-hospital ICU antimicrobial usage seed data & block directives (m04-med-04-kindness-7)."""

WARDS = [
    {"ward_id": "ICU-01", "hospital": "St. Jude Metro",      "drug_class": "CARBAPENEM",    "dot_days": 360},
    {"ward_id": "ICU-02", "hospital": "Harborview North",    "drug_class": "GLYCOPEPTIDE",  "dot_days": 410},
    {"ward_id": "ICU-03", "hospital": "Cedar Sinai Annex",   "drug_class": "OXAZOLIDINONE", "dot_days": 280},
    {"ward_id": "ICU-04", "hospital": "Mercy Trauma Center", "drug_class": "POLYMYXIN",     "dot_days": 320},
    {"ward_id": "ICU-05", "hospital": "Lakeside Regional",   "drug_class": "CARBAPENEM",    "dot_days": 450},
    {"ward_id": "ICU-06", "hospital": "Summit Medical",      "drug_class": "GLYCOPEPTIDE",  "dot_days": 390},
    {"ward_id": "ICU-07", "hospital": "Pacific General",     "drug_class": "OXAZOLIDINONE", "dot_days": 420},
    {"ward_id": "ICU-08", "hospital": "Crestview Clinical",  "drug_class": "POLYMYXIN",     "dot_days": 210},
]

DDD_FACTORS = {
    "CARBAPENEM": 3,
    "GLYCOPEPTIDE": 2,
    "OXAZOLIDINONE": 4,
    "POLYMYXIN": 5,
}

STEWARDSHIP_RULES = {
    "high_burden_dot_threshold": 400,
    "escalated_audit_penalty_pts": 150,
}

DIRECTIVES = {
    "B1": {
        "event_class": "STEWARDSHIP_OVERRIDE_NOTICE",
        "block": "B1",
        "ward_id": "ICU-01",
        "action": "DOT_RECONCILIATION",
        "delta_dot_days": 60,
        "detail": "Late eMAR pharmacy reconciliation added +60 DOT days to ICU-01 (360 -> 420), crossing 400-DOT escalation threshold.",
    },
    "B2": {
        "event_class": "STEWARDSHIP_OVERRIDE_NOTICE",
        "block": "B2",
        "ward_id": "ICU-04",
        "action": "FORMULARY_SWITCH",
        "new_drug_class": "CARBAPENEM",
        "detail": "Antibiogram update switched ICU-04 primary salvage regimen from POLYMYXIN to CARBAPENEM (weight 5 -> 3).",
    },
    "B3": {
        "event_class": "STEWARDSHIP_OVERRIDE_NOTICE",
        "block": "B3",
        "ward_id": "ICU-06",
        "action": "WARD_CLOSURE",
        "detail": "HVAC isolation remodel closed ICU-06; exclude ward from active regional surveillance tally.",
    },
    "B4": {
        "event_class": "STEWARDSHIP_OVERRIDE_NOTICE",
        "block": "B4",
        "ward_id": "ICU-07",
        "action": "DOT_RECONCILIATION",
        "delta_dot_days": -50,
        "detail": "Duplicate IV-to-PO step-down entries removed from ICU-07 (-50 DOT, 420 -> 370), dropping below escalation threshold.",
    },
}

SEAL = "ICU-ABX-SURV-M04-04"
