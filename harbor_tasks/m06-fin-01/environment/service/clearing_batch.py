"""Interbank clearinghouse batch-tranche 2PC settlement schedule (m06-fin-01)."""
from __future__ import annotations

TRANCHES = [
    {
        "tranche_id": "TRANCHE-A",
        "corridor": "EUR-USD",
        "transfers": [
            {"tx_id": "CLR-101", "counterparty": "NordBank", "amount_usd": 125000},
            {"tx_id": "CLR-102", "counterparty": "AlpineTrust", "amount_usd": 94000},
            {"tx_id": "CLR-103", "counterparty": "PacificSec", "amount_usd": 182000},
            {"tx_id": "CLR-104", "counterparty": "IberiaBank", "amount_usd": 67500},
        ],
    },
    {
        "tranche_id": "TRANCHE-B",
        "corridor": "GBP-USD",
        "transfers": [
            {"tx_id": "CLR-105", "counterparty": "CrownClear", "amount_usd": 215000},
            {"tx_id": "CLR-106", "counterparty": "HelvetiaFX", "amount_usd": 143000},
            {"tx_id": "CLR-107", "counterparty": "BalticExch", "amount_usd": 88500},
            {"tx_id": "CLR-108", "counterparty": "SolisBank", "amount_usd": 165000},
        ],
    },
    {
        "tranche_id": "TRANCHE-C",
        "corridor": "SGD-USD",
        "transfers": [
            {"tx_id": "CLR-109", "counterparty": "MeridianBk", "amount_usd": 134000},
            {"tx_id": "CLR-110", "counterparty": "DanubiaSec", "amount_usd": 76000},
            {"tx_id": "CLR-111", "counterparty": "TasmanClr", "amount_usd": 198000},
            {"tx_id": "CLR-112", "counterparty": "VeridianFX", "amount_usd": 112000},
        ],
    },
]

TRANSFERS = [
    {**t, "tranche_id": tr["tranche_id"], "corridor": tr["corridor"]}
    for tr in TRANCHES
    for t in tr["transfers"]
]

TRANCHE_MAP = {tr["tranche_id"]: tr for tr in TRANCHES}
TX_MAP = {t["tx_id"]: t for t in TRANSFERS}

# Fault schedule (active when fault injection is enabled)
# TRANCHE-A: 2 consecutive pre-commit 503 rollbacks before succeeding on attempt 3
TRANCHE_A_PRE_COMMIT_503_LIMIT = 2

# TRANCHE-B: first batch commit returns HTTP 207 PARTIAL_FAILURE:
#   CLR-105 & CLR-106 are persisted; CLR-107 rolls back transiently; CLR-108 fails with stale etag (rebased to v2)
TRANCHE_B_PARTIAL_PERSISTED = ("CLR-105", "CLR-106")
TRANCHE_B_PARTIAL_TRANSIENT = ("CLR-107",)
TRANCHE_B_STALE_ETAG_TX = "CLR-108"
TRANCHE_B_REBASED_ETAG = "v2"

# TRANCHE-C: first batch commit returns HTTP 504 GATEWAY_TIMEOUT (dropped receipt):
#   CLR-109, CLR-110, CLR-111 are already persisted; CLR-112 was not committed.
#   First incremental resume attempt for CLR-112 hits 1 pre-commit 503 rollback before succeeding.
TRANCHE_C_DROPPED_RECEIPT_PERSISTED = ("CLR-109", "CLR-110", "CLR-111")
TRANCHE_C_TAIL_TX = "CLR-112"
TRANCHE_C_TAIL_503_LIMIT = 1

CLOSE_SEAL = "CLR-2PC-M06-01"
