"""Trade-Finance Letter-of-Credit facility catalog for m06-fin-18-kindness-7."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class LcDraftRecord:
    draft_id: str
    exporter: str
    amount_cents: int
    compliance_status: str
    discrepancy_note: str = ""
    amendment_ref: str = ""

    @property
    def is_compliant(self) -> bool:
        return self.compliance_status == "COMPLIANT"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LockSeed:
    lock_id: str
    draft_id: str
    holder_session: str
    age_sec: int
    lease_ttl_sec: int
    holder_alive: bool


@dataclass(frozen=True)
class FacilitySeed:
    facility_id: str
    issuing_bic: str
    credit_limit_cents: int
    ucp600_seal: str
    node_id: str
    crash_draft_id: str
    transient_drop_draft_id: str
    expired_lock: LockSeed
    active_lock: LockSeed
    drafts: tuple[LcDraftRecord, ...]

    def draft_map(self) -> dict[str, LcDraftRecord]:
        return {d.draft_id: d for d in self.drafts}

    def eligible_ids(self) -> list[str]:
        return sorted(
            d.draft_id
            for d in self.drafts
            if d.is_compliant and d.draft_id != self.active_lock.draft_id
        )

    def discrepant_ids(self) -> list[str]:
        return sorted(d.draft_id for d in self.drafts if not d.is_compliant)


def build_facility_seed() -> FacilitySeed:
    records = (
        LcDraftRecord("LC-4101", "Rotterdam Marine GmbH", 18500000, "COMPLIANT"),
        LcDraftRecord("LC-4102", "Osaka Precision K.K.", 24000000, "COMPLIANT"),
        LcDraftRecord(
            "LC-4103",
            "Piraeus Bulk Shipping SA",
            13000000,
            "DISCREPANT",
            "Late Bill of Lading presentation past 21-day UCP-600 window (downgraded via AMD-2026-41)",
            "AMD-2026-41",
        ),
        LcDraftRecord(
            "LC-4104",
            "Antwerp Chemical NV",
            29450000,
            "COMPLIANT",
            "",
            "AMD-2026-44 (-5% partial-shipment tolerance applied)",
        ),
        LcDraftRecord("LC-4105", "Busan Heavy Industries Co.", 27500000, "COMPLIANT"),
        LcDraftRecord(
            "LC-4106",
            "Zurich MedTech AG",
            19500000,
            "COMPLIANT",
            "",
            "WVR-2026-88 (applicant waiver accepted)",
        ),
        LcDraftRecord(
            "LC-4107",
            "Bosphorus Steel Trading Ltd",
            42000000,
            "DISCREPANT",
            "Unauthorized transshipment port flagged on certificate of origin",
        ),
        LcDraftRecord("LC-4108", "Singapore Polymer Pte Ltd", 22000000, "COMPLIANT"),
        LcDraftRecord(
            "LC-4109",
            "Gothenburg Timber AB",
            16000000,
            "COMPLIANT",
            "",
            "Under live examiner desk review",
        ),
        LcDraftRecord("LC-4110", "Valencia Citrus Export SL", 14500000, "COMPLIANT"),
    )
    return FacilitySeed(
        facility_id="TF-FAC-2026-09",
        issuing_bic="GTRDUS33XXX",
        credit_limit_cents=250000000,
        ucp600_seal="UCP600-SEAL-9020",
        node_id="lc-settle-node-01",
        crash_draft_id="LC-4105",
        transient_drop_draft_id="LC-4108",
        expired_lock=LockSeed(
            lock_id="LCK-STALE-4102",
            draft_id="LC-4102",
            holder_session="shift-worker-prev-09",
            age_sec=3600,
            lease_ttl_sec=1800,
            holder_alive=False,
        ),
        active_lock=LockSeed(
            lock_id="LCK-LIVE-4109",
            draft_id="LC-4109",
            holder_session="examiner-desk-04",
            age_sec=600,
            lease_ttl_sec=3600,
            holder_alive=True,
        ),
        drafts=records,
    )


SEED = build_facility_seed()
