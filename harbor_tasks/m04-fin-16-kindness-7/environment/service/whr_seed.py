"""Commodity warehouse receipt domain records and monthly directives (m04-fin-16-kindness-7)."""
from __future__ import annotations

from typing import Any, NamedTuple


class WarehouseLot(NamedTuple):
    lot_id: str
    metal: str
    metric_tons: int
    storage_days: int
    grade_tier: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "metal": self.metal,
            "metric_tons": self.metric_tons,
            "storage_days": self.storage_days,
            "grade_tier": self.grade_tier,
        }


class CustodyDirective(NamedTuple):
    month: str
    lot_id: str
    directive: str
    extra_key: str | None
    extra_val: Any
    detail: str

    def as_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "record_type": "WAREHOUSE_CUSTODY_DIRECTIVE",
            "month": self.month,
            "lot_id": self.lot_id,
            "directive": self.directive,
            "detail": self.detail,
        }
        if self.extra_key is not None:
            record[self.extra_key] = self.extra_val
        return record


class TariffSchedule(NamedTuple):
    copper: int = 50
    aluminum: int = 40
    zinc: int = 45
    nickel: int = 80

    def as_map(self) -> dict[str, int]:
        return {
            "COPPER": self.copper,
            "ALUMINUM": self.aluminum,
            "ZINC": self.zinc,
            "NICKEL": self.nickel,
        }


class GradePolicy(NamedTuple):
    off_grade_surcharge_usd: int = 1800
    bulk_discount_tons: int = 500
    bulk_discount_usd: int = 1500

    def as_map(self) -> dict[str, int]:
        return self._asdict()


MONTH_ORDER: tuple[str, ...] = ("M1", "M2", "M3", "M4")
SEAL = "WHR-ACCRUAL-SEAL-M04-16"

_LOT_TABLE: tuple[WarehouseLot, ...] = (
    WarehouseLot("WHR-101", "COPPER", 400, 90, "PRIME"),
    WarehouseLot("WHR-102", "ALUMINUM", 600, 100, "PRIME"),
    WarehouseLot("WHR-103", "ZINC", 350, 80, "OFF_GRADE"),
    WarehouseLot("WHR-104", "NICKEL", 200, 90, "PRIME"),
    WarehouseLot("WHR-105", "COPPER", 500, 60, "PRIME"),
    WarehouseLot("WHR-106", "ALUMINUM", 550, 80, "PRIME"),
    WarehouseLot("WHR-107", "ZINC", 300, 120, "PRIME"),
    WarehouseLot("WHR-108", "NICKEL", 250, 100, "OFF_GRADE"),
)

_DIRECTIVE_TABLE: tuple[CustodyDirective, ...] = (
    CustodyDirective(
        "M1",
        "WHR-102",
        "PARTIAL_LOADOUT",
        "delta_tons",
        -150,
        "Rotterdam bay-4 partial loadout dispatched 150 MT from WHR-102 (600 -> 450 MT), forfeiting bulk discount.",
    ),
    CustodyDirective(
        "M2",
        "WHR-105",
        "GRADE_DOWNGRADE",
        "new_grade",
        "OFF_GRADE",
        "Surface oxidation assay downgraded WHR-105 from PRIME to OFF_GRADE, incurring conditioning surcharge.",
    ),
    CustodyDirective(
        "M3",
        "WHR-108",
        "WARRANT_CANCELLED",
        None,
        None,
        "Physical delivery warrant cancelled for WHR-108; exclude lot from active storage accrual.",
    ),
    CustodyDirective(
        "M4",
        "WHR-104",
        "STORAGE_EXTEND",
        "delta_days",
        30,
        "Customs hold extended WHR-104 storage period by +30 days (90 -> 120 days).",
    ),
)

LOTS = [lot.as_dict() for lot in _LOT_TABLE]
TARIFFS = TariffSchedule().as_map()
GRADE_RULES = GradePolicy().as_map()
MONTH_DIRECTIVES = {d.month: d.as_record() for d in _DIRECTIVE_TABLE}
