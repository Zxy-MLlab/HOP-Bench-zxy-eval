"""Controlled-substance DEA schedule & PDMP clinical rules."""
DAILY_MME_LIMIT = 90
PRESCRIPTIONS = [
    {"rx_code": "RX-701", "drug": "Hydrocodone", "mme_day": 45, "pdmp_flag": "OK"},
    {"rx_code": "RX-702", "drug": "Oxycodone",   "mme_day": 120, "pdmp_flag": "OK"},
    {"rx_code": "RX-703", "drug": "Fentanyl",    "mme_day": 80,  "pdmp_flag": "CONTRAINDICATED"},
    {"rx_code": "RX-704", "drug": "Morphine",    "mme_day": 135, "pdmp_flag": "OK"},
    {"rx_code": "RX-705", "drug": "Tramadol",    "mme_day": 30,  "pdmp_flag": "OK"},
    {"rx_code": "RX-706", "drug": "Hydromorphone","mme_day": 75, "pdmp_flag": "OK"},  # PDMP cursor page 2 -> CONTRAINDICATED
    {"rx_code": "RX-707", "drug": "Oxycodone",   "mme_day": 105, "pdmp_flag": "OK"},
    {"rx_code": "RX-708", "drug": "Codeine",     "mme_day": 25,  "pdmp_flag": "OK"},
]
PDMP_BLOCKED_RX = "RX-706"
MANIFEST_SEAL = "DEA-PHARM-SEAL-21"
