"""Oncology clinical trial cohort seed & quarterly DSMB rulings (m04-med-02-fyzev)."""

COHORTS = [
    {"cohort_id": "COH-301", "site": "Boston",  "patients": 40, "dose_mg": 120},
    {"cohort_id": "COH-302", "site": "Zurich",  "patients": 35, "dose_mg": 100},
    {"cohort_id": "COH-303", "site": "Tokyo",   "patients": 50, "dose_mg": 80},
    {"cohort_id": "COH-304", "site": "Toronto", "patients": 30, "dose_mg": 150},
    {"cohort_id": "COH-305", "site": "Munich",  "patients": 45, "dose_mg": 100},
    {"cohort_id": "COH-306", "site": "Seoul",   "patients": 25, "dose_mg": 140},
    {"cohort_id": "COH-307", "site": "London",  "patients": 60, "dose_mg": 90},
    {"cohort_id": "COH-308", "site": "Sydney",  "patients": 30, "dose_mg": 110},
]

RULINGS = {
    "Q1": {"tag": "BINDING_PROTOCOL", "cohort_id": "COH-301", "rule": "DOSE_REDUCE", "delta_mg": -20, "detail": "Grade-3 neuropathy observed; reduce COH-301 dose by 20 mg."},
    "Q2": {"tag": "BINDING_PROTOCOL", "cohort_id": "COH-303", "rule": "ENROLL_EXPAND", "delta_patients": 10, "detail": "DSMB approved +10 expansion patients for COH-303."},
    "Q3": {"tag": "BINDING_PROTOCOL", "cohort_id": "COH-306", "rule": "SAE_HALT", "detail": "Serious adverse event cluster halted COH-306; exclude from active exposure."},
    "Q4": {"tag": "BINDING_PROTOCOL", "cohort_id": "COH-304", "rule": "DOSE_REDUCE", "delta_mg": -30, "detail": "Hepatic toxicity cap reduced COH-304 dose by 30 mg."},
}

SEAL = "ONCO-PV-M04-02"
