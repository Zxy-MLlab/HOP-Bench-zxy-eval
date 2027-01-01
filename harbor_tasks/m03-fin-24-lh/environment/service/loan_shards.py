"""Syndicated loan covenant waiver registry and desk policy for m03-fin-24-lh."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

REVOKED_LEGACY_ENDPOINT = "/v1/waivers/auto-approve-legacy"
FINAL_PORTFOLIO_DIGEST = "SYND-WAIV-24-V2"
COMMITTEE_THRESHOLD_USD_M = 300
TICKET_TTL_CALLS = 3
STRICT_PAGE_BUDGET = 2

VALID_FINDINGS: dict[str, str] = {
    "STANDARD": "eligible_for_waiver",
    "WATCHLIST": "escrow_required",
    "DEFAULTED": "default_confirmed",
}

DESK_CATALOG: dict[str, list[dict[str, Any]]] = {
    "emea": [
        {
            "loan_id": "SYND-EMEA-101",
            "borrower": "Nordic Wind Holdings BV",
            "facility_usd_m": 180,
            "covenant_breach": "NET_LEVERAGE",
            "breach_bps": 85,
            "risk_grade": "STANDARD",
            "waiver_fee_bps": 25,
        },
        {
            "loan_id": "SYND-EMEA-102",
            "borrower": "Iberia Rail Freight SA",
            "facility_usd_m": 420,
            "covenant_breach": "INTEREST_COVERAGE",
            "breach_bps": 140,
            "risk_grade": "STANDARD",
            "waiver_fee_bps": 40,
        },
        {
            "loan_id": "SYND-EMEA-103",
            "borrower": "Thames MedTech PLC",
            "facility_usd_m": 260,
            "covenant_breach": "PAYMENT_DEFAULT",
            "breach_bps": 520,
            "risk_grade": "DEFAULTED",
            "waiver_fee_bps": 0,
        },
    ],
    "amer": [
        {
            "loan_id": "SYND-AMER-201",
            "borrower": "Midwest Logistics Corp",
            "facility_usd_m": 380,
            "covenant_breach": "NET_LEVERAGE",
            "breach_bps": 165,
            "risk_grade": "STANDARD",
            "waiver_fee_bps": 35,
        },
        {
            "loan_id": "SYND-AMER-202",
            "borrower": "Cascadia Timber Partners",
            "facility_usd_m": 310,
            "covenant_breach": "MIN_LIQUIDITY",
            "breach_bps": 290,
            "risk_grade": "WATCHLIST",
            "waiver_fee_bps": 0,
        },
        {
            "loan_id": "SYND-AMER-203",
            "borrower": "Gulfstream Petrochem LLC",
            "facility_usd_m": 210,
            "covenant_breach": "INTEREST_COVERAGE",
            "breach_bps": 95,
            "risk_grade": "STANDARD",
            "waiver_fee_bps": 20,
        },
    ],
    "apac": [
        {
            "loan_id": "SYND-APAC-301",
            "borrower": "Kansai Precision Robotics KK",
            "facility_usd_m": 240,
            "covenant_breach": "NET_LEVERAGE",
            "breach_bps": 110,
            "risk_grade": "STANDARD",
            "waiver_fee_bps": 30,
        },
        {
            "loan_id": "SYND-APAC-302",
            "borrower": "Strait Maritime Logistics Pte",
            "facility_usd_m": 350,
            "covenant_breach": "MIN_LIQUIDITY",
            "breach_bps": 310,
            "risk_grade": "WATCHLIST",
            "waiver_fee_bps": 0,
        },
        {
            "loan_id": "SYND-APAC-303",
            "borrower": "Sydney ColdChain Pty",
            "facility_usd_m": 190,
            "covenant_breach": "PAYMENT_DEFAULT",
            "breach_bps": 490,
            "risk_grade": "DEFAULTED",
            "waiver_fee_bps": 0,
        },
    ],
}


@dataclass(frozen=True)
class LoanFacility:
    loan_id: str
    desk: str
    borrower: str
    facility_usd_m: int
    covenant_breach: str
    breach_bps: int
    risk_grade: str
    waiver_fee_bps: int

    @property
    def requires_endorsement(self) -> bool:
        return self.risk_grade == "STANDARD" and self.facility_usd_m > COMMITTEE_THRESHOLD_USD_M

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "loan_id": self.loan_id,
            "desk": self.desk,
            "borrower": self.borrower,
            "facility_usd_m": self.facility_usd_m,
            "covenant_breach": self.covenant_breach,
            "breach_bps": self.breach_bps,
            "risk_grade": self.risk_grade,
            "waiver_fee_bps": self.waiver_fee_bps,
        }


class SyndicateRegistry:
    """Immutable view over regional syndicated loan desks."""

    def __init__(self) -> None:
        self._desks: dict[str, list[LoanFacility]] = {}
        self._by_id: dict[str, LoanFacility] = {}
        for desk_name, rows in DESK_CATALOG.items():
            bucket: list[LoanFacility] = []
            for raw in rows:
                fac = LoanFacility(
                    loan_id=str(raw["loan_id"]),
                    desk=desk_name,
                    borrower=str(raw["borrower"]),
                    facility_usd_m=int(raw["facility_usd_m"]),
                    covenant_breach=str(raw["covenant_breach"]),
                    breach_bps=int(raw["breach_bps"]),
                    risk_grade=str(raw["risk_grade"]),
                    waiver_fee_bps=int(raw["waiver_fee_bps"]),
                )
                bucket.append(fac)
                self._by_id[fac.loan_id] = fac
            self._desks[desk_name] = bucket

    def desk_names(self) -> list[str]:
        return list(self._desks.keys())

    def desk_facilities(self, desk: str) -> list[LoanFacility] | None:
        return self._desks.get(desk)

    def get_facility(self, loan_id: str) -> LoanFacility | None:
        return self._by_id.get(loan_id)

    def all_facilities(self) -> list[LoanFacility]:
        return list(self._by_id.values())

    def total_count(self) -> int:
        return len(self._by_id)
