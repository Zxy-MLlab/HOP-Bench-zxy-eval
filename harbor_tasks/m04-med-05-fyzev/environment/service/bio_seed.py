"""Regional biobank cryo-freezer seed data & deviation windows (m04-med-05-fyzev)."""

FREEZERS = [
    {"freezer_id": "CRYO-A1", "specimen_type": "PBMC",        "stored_aliquots": 300, "excursion_minutes": 25},
    {"freezer_id": "CRYO-A2", "specimen_type": "RNA_EXTRACT", "stored_aliquots": 240, "excursion_minutes": 30},
    {"freezer_id": "CRYO-A3", "specimen_type": "TISSUE_CORE", "stored_aliquots": 360, "excursion_minutes": 50},
    {"freezer_id": "CRYO-A4", "specimen_type": "PLASMA",      "stored_aliquots": 500, "excursion_minutes": 40},
    {"freezer_id": "CRYO-A5", "specimen_type": "PBMC",        "stored_aliquots": 420, "excursion_minutes": 20},
    {"freezer_id": "CRYO-A6", "specimen_type": "RNA_EXTRACT", "stored_aliquots": 180, "excursion_minutes": 50},
    {"freezer_id": "CRYO-A7", "specimen_type": "TISSUE_CORE", "stored_aliquots": 400, "excursion_minutes": 60},
    {"freezer_id": "CRYO-A8", "specimen_type": "PLASMA",      "stored_aliquots": 600, "excursion_minutes": 35},
]

STABILITY = {
    "PBMC": 4,
    "PLASMA": 1,
    "RNA_EXTRACT": 5,
    "TISSUE_CORE": 2,
}

POLICY = {
    "critical_excursion_min": 45,
    "thermal_shock_penalty_units": 2500,
}

WINDOW_DIRECTIVES = {
    "W1": {
        "record_type": "COLDCHAIN_DEVIATION_EVENT",
        "window": "W1",
        "freezer_id": "CRYO-A2",
        "event_code": "LN2_VALVE_DRIFT",
        "delta_excursion_min": 20,
        "detail": "Liquid nitrogen fill valve drift added +20 excursion minutes to CRYO-A2 (30 -> 50 min), crossing 45-min thermal shock threshold.",
    },
    "W2": {
        "record_type": "COLDCHAIN_DEVIATION_EVENT",
        "window": "W2",
        "freezer_id": "CRYO-A5",
        "event_code": "ALIQUOT_TRANSFER",
        "delta_aliquots": -120,
        "detail": "Scheduled biobank shipment removed 120 PBMC aliquots from CRYO-A5 (420 -> 300 aliquots).",
    },
    "W3": {
        "record_type": "COLDCHAIN_DEVIATION_EVENT",
        "window": "W3",
        "freezer_id": "CRYO-A7",
        "event_code": "UNIT_CONDEMNED",
        "detail": "Vacuum jacket rupture condemned CRYO-A7; exclude unit from viable biobank pool.",
    },
    "W4": {
        "record_type": "COLDCHAIN_DEVIATION_EVENT",
        "window": "W4",
        "freezer_id": "CRYO-A3",
        "event_code": "SENSOR_RECALIBRATION",
        "delta_excursion_min": -15,
        "detail": "NIST thermocouple recalibration deducted 15 false-positive excursion minutes from CRYO-A3 (50 -> 35 min), below shock threshold.",
    },
}

SEAL = "BIO-CRYO-CERT-M04-05"
