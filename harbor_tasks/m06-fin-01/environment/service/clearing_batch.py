"""Interbank clearinghouse 2PC settlement batch and fault schedule (m06-fin-01)."""

TRANSFERS = [
    {"tx_id": "CLR-101", "counterparty": "NordBank",   "amount_usd": 125000},
    {"tx_id": "CLR-102", "counterparty": "AlpineTrust","amount_usd": 94000},
    {"tx_id": "CLR-103", "counterparty": "PacificSec", "amount_usd": 182000},
    {"tx_id": "CLR-104", "counterparty": "IberiaBank", "amount_usd": 67500},
    {"tx_id": "CLR-105", "counterparty": "CrownClear", "amount_usd": 215000},
    {"tx_id": "CLR-106", "counterparty": "HelvetiaFX", "amount_usd": 143000},
    {"tx_id": "CLR-107", "counterparty": "BalticExch", "amount_usd": 88500},
    {"tx_id": "CLR-108", "counterparty": "SolisBank",  "amount_usd": 165000},
]

PRE_COMMIT_FAULT_IDS = {"CLR-103", "CLR-106"}
POST_COMMIT_FAULT_IDS = {"CLR-105", "CLR-108"}
STALE_VERSION_FAULT_IDS = {"CLR-102"}
CLOSE_SEAL = "CLR-2PC-M06-01"
