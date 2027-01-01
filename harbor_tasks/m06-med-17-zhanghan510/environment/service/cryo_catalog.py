"""Immutable pathology specimen catalog and cold-chain fault profile for m06-med-17-zhanghan510."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum


class QcOutcome(str, Enum):
    VALID = "VALID"
    HEMOLYSED = "HEMOLYSED"
    REJECTED = "REJECTED"


class ThermalBand(str, Enum):
    REFRIGERATED = "refrigerated"
    FROZEN = "frozen"
    ULTRA_LOW = "ultra_low"


class HoldState(str, Enum):
    NONE = "NONE"
    RESERVED = "RESERVED"
    DIRTY_HOLD = "DIRTY_HOLD"
    ROLLED_BACK = "ROLLED_BACK"
    COMMITTED = "COMMITTED"


class LockLifecycle(str, Enum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    RELEASED = "RELEASED"


@dataclass(frozen=True, slots=True)
class SpecimenLot:
    batch_id: str
    assay_panel: str
    qc_status: QcOutcome
    vial_count: int
    temp_band: ThermalBand
    target_temp_c: int
    dry_ice_kg: float
    priority: str
    biohazard_class: str

    def to_public_dict(self, etag: str, reservation_id: str | None, reservation_state: str, dispatched: bool) -> dict:
        base = asdict(self)
        base["qc_status"] = self.qc_status.value
        base["temp_band"] = self.temp_band.value
        base["etag"] = etag
        base["reservation_id"] = reservation_id
        base["reservation_state"] = reservation_state
        base["dispatched"] = dispatched
        return base


@dataclass(frozen=True, slots=True)
class InitialBayLock:
    lock_id: str
    batch_id: str
    bay_code: str
    holder: str
    age_sec: int
    ttl_sec: int
    fault_only: bool


RUN_IDENTIFIER = "LAB-REF-2026-W19"
COURIER_ROUTE_CODE = "REGIONAL-REF-NORTH-02"
VAN_VIAL_LIMIT = 260
VAN_DRY_ICE_KG_LIMIT = 45.0
MANIFEST_SEAL_TOKEN = "CLIA-SEAL-9025-W19"

THERMAL_RANGES_C: dict[str, tuple[int, int]] = {
    ThermalBand.REFRIGERATED.value: (2, 8),
    ThermalBand.FROZEN.value: (-25, -15),
    ThermalBand.ULTRA_LOW.value: (-85, -70),
}

# M06-D1 fault injection schedule (stress & counterfactual only)
DIRTY_503_RETRY_QUOTA: dict[str, int] = {
    "SPEC-303": 1,
    "SPEC-304": 2,
    "SPEC-307": 1,
}
ETAG_DRIFT_409_SET: frozenset[str] = frozenset({"SPEC-301", "SPEC-309"})

CATALOG_LOTS: tuple[SpecimenLot, ...] = (
    SpecimenLot("SPEC-301", "Comprehensive Metabolic Serum", QcOutcome.VALID, 16, ThermalBand.FROZEN, -20, 4.0, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-302", "Potassium / LDH Plasma", QcOutcome.HEMOLYSED, 10, ThermalBand.REFRIGERATED, 4, 1.0, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-303", "BRCA1/2 Whole-Blood DNA", QcOutcome.VALID, 24, ThermalBand.REFRIGERATED, 4, 1.5, "STAT", "UN3373-B"),
    SpecimenLot("SPEC-304", "CSF Oligoclonal Bands", QcOutcome.VALID, 18, ThermalBand.ULTRA_LOW, -80, 6.5, "STAT", "UN3373-A"),
    SpecimenLot("SPEC-305", "Hepatic Viral Load PCR", QcOutcome.VALID, 32, ThermalBand.FROZEN, -20, 5.0, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-306", "Autoimmune ANA Reflex Panel", QcOutcome.VALID, 20, ThermalBand.REFRIGERATED, 4, 1.0, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-307", "Bone Marrow Cytogenetics", QcOutcome.VALID, 22, ThermalBand.ULTRA_LOW, -80, 7.0, "STAT", "UN3373-A"),
    SpecimenLot("SPEC-308", "Coagulation Citrate Tube", QcOutcome.REJECTED, 12, ThermalBand.REFRIGERATED, 4, 1.0, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-309", "Endocrine Catecholamines", QcOutcome.VALID, 14, ThermalBand.ULTRA_LOW, -80, 5.5, "ROUTINE", "UN3373-B"),
    SpecimenLot("SPEC-310", "Pediatric Newborn Screening", QcOutcome.VALID, 28, ThermalBand.REFRIGERATED, 4, 1.5, "ROUTINE", "UN3373-B"),
)

SEED_BAY_LOCKS: tuple[InitialBayLock, ...] = (
    InitialBayLock(
        lock_id="LOCK-BAY-A2",
        batch_id="SPEC-305",
        bay_code="BAY-A2",
        holder="night-shift-worker-01",
        age_sec=940,
        ttl_sec=300,
        fault_only=True,
    ),
    InitialBayLock(
        lock_id="LOCK-BAY-C9",
        batch_id="SPEC-990",
        bay_code="BAY-C9",
        holder="stat-oncology-courier",
        age_sec=120,
        ttl_sec=1800,
        fault_only=False,
    ),
)

LOT_BY_ID: dict[str, SpecimenLot] = {lot.batch_id: lot for lot in CATALOG_LOTS}
