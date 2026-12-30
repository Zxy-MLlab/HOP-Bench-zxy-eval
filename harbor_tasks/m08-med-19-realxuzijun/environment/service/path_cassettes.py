"""Static opening biopsy cassettes and station telemetry for Surgical Pathology Cold-Chain (m08-med-19-realxuzijun)."""

GENESIS_DIGEST = "GENESIS-PATH-M08-19"
STATION_ORDER = ("GROSSING", "EMBEDDING", "MICROSCOPY")

OPENING_CASSETTES = {
    "PATH-C01": {
        "tissue_site": "BREAST_CORE",
        "cold_ischemia_min": 18,
        "formalin_fix_hr": 4.0,
        "chamber_temp_c": 4.2,
        "excursion_events": 0,
        "integrity_status": "DEVIATION_REVIEW",
    },
    "PATH-C02": {
        "tissue_site": "LUNG_WEDGE",
        "cold_ischemia_min": 24,
        "formalin_fix_hr": 5.5,
        "chamber_temp_c": 4.8,
        "excursion_events": 0,
        "integrity_status": "DEVIATION_REVIEW",
    },
    "PATH-C03": {
        "tissue_site": "COLON_POLYP",
        "cold_ischemia_min": 15,
        "formalin_fix_hr": 6.5,
        "chamber_temp_c": 5.0,
        "excursion_events": 0,
        "integrity_status": "VALIDATED_PASS",
    },
    "PATH-C04": {
        "tissue_site": "THYROID_LOBE",
        "cold_ischemia_min": 32,
        "formalin_fix_hr": 2.0,
        "chamber_temp_c": 4.5,
        "excursion_events": 0,
        "integrity_status": "DEVIATION_REVIEW",
    },
    "PATH-C05": {
        "tissue_site": "PROSTATE_CORE",
        "cold_ischemia_min": 22,
        "formalin_fix_hr": 12.0,
        "chamber_temp_c": 5.2,
        "excursion_events": 0,
        "integrity_status": "VALIDATED_PASS",
    },
    "PATH-C06": {
        "tissue_site": "LIVER_BIOPSY",
        "cold_ischemia_min": 44,
        "formalin_fix_hr": 8.0,
        "chamber_temp_c": 5.8,
        "excursion_events": 0,
        "integrity_status": "VALIDATED_PASS",
    },
    "PATH-C07": {
        "tissue_site": "LYMPH_NODE",
        "cold_ischemia_min": 12,
        "formalin_fix_hr": 7.0,
        "chamber_temp_c": 4.1,
        "excursion_events": 0,
        "integrity_status": "VALIDATED_PASS",
    },
    "PATH-C08": {
        "tissue_site": "SKIN_EXCISION",
        "cold_ischemia_min": 28,
        "formalin_fix_hr": 6.0,
        "chamber_temp_c": 4.9,
        "excursion_events": 0,
        "integrity_status": "VALIDATED_PASS",
    },
}

STATION_EVENTS = {
    "GROSSING": {
        "PATH-C01": {"added_ischemia_min": 6, "added_fixation_hr": 5.0, "station_temp_c": 4.5, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C02": {"added_ischemia_min": 8, "added_fixation_hr": 6.0, "station_temp_c": 5.1, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C03": {"added_ischemia_min": 5, "added_fixation_hr": 4.5, "station_temp_c": 9.4, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C04": {"added_ischemia_min": 10, "added_fixation_hr": 1.5, "station_temp_c": 4.4, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C05": {"added_ischemia_min": 4, "added_fixation_hr": 8.0, "station_temp_c": 4.9, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C06": {"added_ischemia_min": 14, "added_fixation_hr": 6.5, "station_temp_c": 5.5, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C07": {"added_ischemia_min": 4, "added_fixation_hr": 5.0, "station_temp_c": 4.3, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": False},
        "PATH-C08": {"added_ischemia_min": 7, "added_fixation_hr": 6.0, "station_temp_c": 10.2, "temp_min_c": 2.0, "temp_max_c": 8.0, "reagent_deviation": True},
    },
    "EMBEDDING": {
        "PATH-C01": {"added_ischemia_min": 0, "added_fixation_hr": 3.5, "station_temp_c": 58.0, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C02": {"added_ischemia_min": 0, "added_fixation_hr": 4.0, "station_temp_c": 59.5, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C03": {"added_ischemia_min": 0, "added_fixation_hr": 3.0, "station_temp_c": 60.0, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C04": {"added_ischemia_min": 0, "added_fixation_hr": 1.0, "station_temp_c": 57.5, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C05": {"added_ischemia_min": 0, "added_fixation_hr": 4.5, "station_temp_c": 60.2, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C06": {"added_ischemia_min": 9, "added_fixation_hr": 4.0, "station_temp_c": 58.5, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C07": {"added_ischemia_min": 0, "added_fixation_hr": 3.0, "station_temp_c": 59.0, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
        "PATH-C08": {"added_ischemia_min": 0, "added_fixation_hr": 3.5, "station_temp_c": 64.5, "temp_min_c": 56.0, "temp_max_c": 62.0, "reagent_deviation": False},
    },
    "MICROSCOPY": {
        "PATH-C01": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 21.0, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C02": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 20.5, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C03": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 21.5, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C04": {"added_ischemia_min": 0, "added_fixation_hr": 0.5, "station_temp_c": 22.0, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C05": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 21.2, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C06": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 20.8, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C07": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 21.4, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
        "PATH-C08": {"added_ischemia_min": 0, "added_fixation_hr": 0.0, "station_temp_c": 21.8, "temp_min_c": 18.0, "temp_max_c": 24.0, "reagent_deviation": False},
    },
}
