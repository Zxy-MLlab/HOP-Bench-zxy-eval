"""Structured trade-finance facility catalog for m06-fin-18-kindness-7."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class DraftSpec:
    draft_id: str
    exporter: str
    amount_cents: int
    compliance_status: str
    discrepancy_note: str = ""

    @property
    def is_compliant(self) -> bool:
        return self.compliance_status == "COMPLIANT"

    def to_wire(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FacilityCatalog:
    facility_id: str
    issuing_bic: str
    credit_limit_cents: int
    ucp600_seal: str
    pre_commit_fault_draft: str
    post_commit_fault_draft: str
    drafts: tuple[DraftSpec, ...]

    def draft_by_id(self) -> dict[str, DraftSpec]:
        return {item.draft_id: item for item in self.drafts}

    def wire_drafts(self) -> list[dict[str, Any]]:
        return [item.to_wire() for item in self.drafts]


def load_facility_catalog() -> FacilityCatalog:
    draft_entries = (
        DraftSpec("LC-4101", "Rotterdam Marine GmbH", 18500000, "COMPLIANT"),
        DraftSpec("LC-4102", "Osaka Precision K.K.", 24000000, "COMPLIANT"),
        DraftSpec(
            "LC-4103",
            "Piraeus Bulk Shipping SA",
            13000000,
            "DISCREPANT",
            "Late Bill of Lading presentation past 21-day UCP-600 window",
        ),
        DraftSpec("LC-4104", "Antwerp Chemical NV", 31000000, "COMPLIANT"),
        DraftSpec("LC-4105", "Busan Heavy Industries Co.", 27500000, "COMPLIANT"),
        DraftSpec("LC-4106", "Zurich MedTech AG", 19500000, "COMPLIANT"),
        DraftSpec(
            "LC-4107",
            "Bosphorus Steel Trading Ltd",
            42000000,
            "DISCREPANT",
            "Unauthorized transshipment port flagged on certificate of origin",
        ),
        DraftSpec("LC-4108", "Singapore Polymer Pte Ltd", 22000000, "COMPLIANT"),
    )
    return FacilityCatalog(
        facility_id="TF-FAC-2026-09",
        issuing_bic="GTRDUS33XXX",
        credit_limit_cents=200000000,
        ucp600_seal="UCP600-SEAL-9020",
        pre_commit_fault_draft="LC-4105",
        post_commit_fault_draft="LC-4106",
        drafts=draft_entries,
    )


CATALOG = load_facility_catalog()
FACILITY_ID = CATALOG.facility_id
ISSUING_BIC = CATALOG.issuing_bic
CREDIT_LIMIT_CENTS = CATALOG.credit_limit_cents
UCP600_SEAL = CATALOG.ucp600_seal
PRE_COMMIT_503_DRAFT = CATALOG.pre_commit_fault_draft
POST_COMMIT_504_DRAFT = CATALOG.post_commit_fault_draft
DRAFTS = CATALOG.wire_drafts()
