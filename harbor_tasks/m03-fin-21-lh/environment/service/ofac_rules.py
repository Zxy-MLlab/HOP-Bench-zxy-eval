"""FX wire sanctions & dual-signoff rule definitions."""
WIRE_THRESHOLD_USD = 50000
FX_RATES = {"USD": 1.0, "EUR": 1.1, "GBP": 1.25}
WIRES = [
    {"wire_id": "FX-401", "ccy": "USD", "raw_amt": 28000, "ofac_state": "CLEAR"},
    {"wire_id": "FX-402", "ccy": "EUR", "raw_amt": 60000, "ofac_state": "CLEAR"},      # 66000 USD -> dual
    {"wire_id": "FX-403", "ccy": "USD", "raw_amt": 41000, "ofac_state": "HOLD"},
    {"wire_id": "FX-404", "ccy": "GBP", "raw_amt": 52000, "ofac_state": "CLEAR"},      # 65000 USD -> dual
    {"wire_id": "FX-405", "ccy": "USD", "raw_amt": 19500, "ofac_state": "CLEAR"},
    {"wire_id": "FX-406", "ccy": "EUR", "raw_amt": 40000, "ofac_state": "CLEAR"},      # 44000 USD; OFAC addendum page 2 -> HOLD!
    {"wire_id": "FX-407", "ccy": "GBP", "raw_amt": 48000, "ofac_state": "CLEAR"},      # 60000 USD -> dual
]
ADDENDUM_BLOCK_ID = "FX-406"
SEAL_CODE = "FX-SWIFT-SEAL-21"

def usd_equiv(w: dict) -> int:
    return int(round(w["raw_amt"] * FX_RATES[w["ccy"]]))
