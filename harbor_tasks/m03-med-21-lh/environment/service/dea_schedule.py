"""Controlled-substance DEA schedule, PDMP stream pages, and clinical rule objects."""
from __future__ import annotations

import enum
import hashlib
from typing import Any

DAILY_MME_LIMIT = 90
PDMP_BLOCKED_RX = "RX-706"
MANIFEST_SEAL = "DEA-PHARM-SEAL-21"


class PdmpStatus(enum.Enum):
    OK = "OK"
    CONTRAINDICATED = "CONTRAINDICATED"


PRESCRIPTIONS: list[dict[str, Any]] = [
    {"rx_code": "RX-701", "drug": "Hydrocodone", "mme_day": 45, "pdmp_flag": "OK"},
    {"rx_code": "RX-702", "drug": "Oxycodone", "mme_day": 120, "pdmp_flag": "OK"},
    {"rx_code": "RX-703", "drug": "Fentanyl", "mme_day": 80, "pdmp_flag": "CONTRAINDICATED"},
    {"rx_code": "RX-704", "drug": "Morphine", "mme_day": 135, "pdmp_flag": "OK"},
    {"rx_code": "RX-705", "drug": "Tramadol", "mme_day": 30, "pdmp_flag": "OK"},
    {"rx_code": "RX-706", "drug": "Hydromorphone", "mme_day": 75, "pdmp_flag": "OK"},
    {"rx_code": "RX-707", "drug": "Oxycodone", "mme_day": 105, "pdmp_flag": "OK"},
    {"rx_code": "RX-708", "drug": "Codeine", "mme_day": 25, "pdmp_flag": "OK"},
]

PDMP_PAGES: dict[str, dict[str, Any]] = {
    "c0": {
        "next_cursor": "c1",
        "complete": False,
        "alerts": [{"id": "P-1", "msg": "State PDMP sync normal for inpatient wing A."}],
    },
    "c1": {
        "next_cursor": "c2",
        "complete": False,
        "alerts": [{"id": "P-2", "msg": "Benzodiazepine interaction check routine pass."}],
    },
    "c2": {
        "next_cursor": None,
        "complete": True,
        "alerts": [
            {
                "id": "P-3",
                "msg": "URGENT PDMP CONTRAINDICATION: RX-706 patient received overlapping methadone fill; reject RX-706.",
            }
        ],
    },
}


class DeaScheduleIndex:
    """Clinical lookup helper for controlled-substance prescriptions."""

    def __init__(self) -> None:
        self._by_code = {item["rx_code"]: item for item in PRESCRIPTIONS}

    def require_order(self, rx_code: str) -> dict[str, Any]:
        order = self._by_code.get(rx_code)
        if order is None:
            raise KeyError(rx_code)
        return order

    @staticmethod
    def is_contraindicated(order: dict[str, Any]) -> bool:
        return order["pdmp_flag"] != PdmpStatus.OK.value or order["rx_code"] == PDMP_BLOCKED_RX

    @staticmethod
    def requires_cosign(order: dict[str, Any]) -> bool:
        return int(order["mme_day"]) > DAILY_MME_LIMIT

    @staticmethod
    def derive_cosign_code(rx_code: str) -> str:
        return "MD-" + hashlib.sha256(f"dea:{rx_code}".encode("utf-8")).hexdigest()[:10]
