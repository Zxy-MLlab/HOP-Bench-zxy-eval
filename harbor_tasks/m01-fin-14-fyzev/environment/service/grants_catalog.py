#!/usr/bin/env python3
"""Domain catalog and mid-flight policy directives for the Matching Grants Endowment Desk."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PolicyDirective:
    policy_version: str
    directive_id: str | None
    effective_round: int
    sector_multipliers: dict[str, tuple[int, int]]
    cross_border_multiplier: tuple[int, int]
    per_grant_cap_usd: int
    min_audit_rating: str
    summary: str


AUDIT_RANK: dict[str, int] = {"A": 3, "B": 2, "C": 1}

KYC_DEFER_POLLS: dict[str, int] = {
    "STANDARD": 3,
    "EXPEDITED": 2,
}

POLICY_DIRECTIVES: dict[str, PolicyDirective] = {
    "P1": PolicyDirective(
        policy_version="P1",
        directive_id=None,
        effective_round=1,
        sector_multipliers={
            "EDUCATION": (1, 1),
            "HEALTH": (1, 1),
            "CLIMATE": (1, 1),
            "CIVIC": (1, 2),
        },
        cross_border_multiplier=(1, 1),
        per_grant_cap_usd=60000,
        min_audit_rating="C",
        summary=(
            "Baseline matching policy: EDUCATION/HEALTH/CLIMATE 1.0x, CIVIC 0.5x, "
            "no cross-border haircut, $60,000 per-grant cap, minimum audit rating C."
        ),
    ),
    "P2": PolicyDirective(
        policy_version="P2",
        directive_id="DIR-2026-02",
        effective_round=3,
        sector_multipliers={
            "EDUCATION": (1, 1),
            "HEALTH": (1, 1),
            "CLIMATE": (1, 1),
            "CIVIC": (1, 2),
        },
        cross_border_multiplier=(3, 4),
        per_grant_cap_usd=60000,
        min_audit_rating="B",
        summary=(
            "Mid-flight override DIR-2026-02: 25% haircut (0.75x) on all CROSS_BORDER grants "
            "and minimum audit rating raised to B, applied retroactively to prior-round allocations."
        ),
    ),
    "P3": PolicyDirective(
        policy_version="P3",
        directive_id="DIR-2026-03",
        effective_round=4,
        sector_multipliers={
            "EDUCATION": (1, 1),
            "HEALTH": (1, 1),
            "CLIMATE": (3, 2),
            "CIVIC": (1, 2),
        },
        cross_border_multiplier=(3, 4),
        per_grant_cap_usd=50000,
        min_audit_rating="B",
        summary=(
            "Mid-flight override DIR-2026-03: CLIMATE matching boosted to 1.5x and per-grant cap "
            "lowered to $50,000 (cross-border 0.75x and min audit rating B remain), applied retroactively."
        ),
    ),
}

ROUND_SCHEDULE: dict[int, dict[str, Any]] = {
    1: {"pool_cap_usd": 160000, "policy_version": "P1", "final_settlement_open": False},
    2: {"pool_cap_usd": 248000, "policy_version": "P1", "final_settlement_open": False},
    3: {"pool_cap_usd": 238000, "policy_version": "P2", "final_settlement_open": False},
    4: {"pool_cap_usd": 300000, "policy_version": "P3", "final_settlement_open": False},
    5: {"pool_cap_usd": 310000, "policy_version": "P3", "final_settlement_open": True},
}

WAVE_APPLICATIONS: list[dict[str, Any]] = [
    # Wave 1
    {
        "grant_id": "GR-101",
        "grantee": "Midwest STEM Fellows Fund",
        "intake_round": 1,
        "sector": "EDUCATION",
        "region": "DOMESTIC",
        "audit_rating": "A",
        "priority_score": 96,
        "private_pledge_usd": 64000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    {
        "grant_id": "GR-102",
        "grantee": "Andean Mobile Clinics Network",
        "intake_round": 1,
        "sector": "HEALTH",
        "region": "CROSS_BORDER",
        "audit_rating": "A",
        "priority_score": 92,
        "private_pledge_usd": 48000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    {
        "grant_id": "GR-103",
        "grantee": "Great Lakes Peatland Trust",
        "intake_round": 1,
        "sector": "CLIMATE",
        "region": "DOMESTIC",
        "audit_rating": "B",
        "priority_score": 88,
        "private_pledge_usd": 32000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    {
        "grant_id": "GR-104",
        "grantee": "Municipal Open-Data Commons",
        "intake_round": 1,
        "sector": "CIVIC",
        "region": "DOMESTIC",
        "audit_rating": "C",
        "priority_score": 84,
        "private_pledge_usd": 40000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    # Wave 2
    {
        "grant_id": "GR-105",
        "grantee": "Appalachian Rural Telehealth Co-op",
        "intake_round": 2,
        "sector": "HEALTH",
        "region": "DOMESTIC",
        "audit_rating": "A",
        "priority_score": 90,
        "private_pledge_usd": 56000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    {
        "grant_id": "GR-107",
        "grantee": "Heartland Literacy Alliance",
        "intake_round": 2,
        "sector": "EDUCATION",
        "region": "DOMESTIC",
        "audit_rating": "B",
        "priority_score": 85,
        "private_pledge_usd": 40000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "PENDING_STALL",
    },
    {
        "grant_id": "GR-106",
        "grantee": "Mekong Delta Mangrove Initiative",
        "intake_round": 2,
        "sector": "CLIMATE",
        "region": "CROSS_BORDER",
        "audit_rating": "B",
        "priority_score": 82,
        "private_pledge_usd": 32000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "SLOW_3",
    },
    # Wave 3
    {
        "grant_id": "GR-108",
        "grantee": "Sahel Maternal Cold-Chain Fund",
        "intake_round": 3,
        "sector": "HEALTH",
        "region": "CROSS_BORDER",
        "audit_rating": "A",
        "priority_score": 86,
        "private_pledge_usd": 40000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    {
        "grant_id": "GR-109",
        "grantee": "Bay Area Community Coding Lab",
        "intake_round": 3,
        "sector": "EDUCATION",
        "region": "DOMESTIC",
        "audit_rating": "C",
        "priority_score": 80,
        "private_pledge_usd": 32000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    # Wave 4
    {
        "grant_id": "GR-110",
        "grantee": "Cascadia Grid-Storage Cooperative",
        "intake_round": 4,
        "sector": "CLIMATE",
        "region": "DOMESTIC",
        "audit_rating": "A",
        "priority_score": 78,
        "private_pledge_usd": 36000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
    # Wave 5
    {
        "grant_id": "GR-111",
        "grantee": "Danube Cross-Border Journalism Guild",
        "intake_round": 5,
        "sector": "CIVIC",
        "region": "CROSS_BORDER",
        "audit_rating": "A",
        "priority_score": 76,
        "private_pledge_usd": 64000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "SLOW_3",
    },
    {
        "grant_id": "GR-112",
        "grantee": "Southwest Pediatric Dental Relief",
        "intake_round": 5,
        "sector": "HEALTH",
        "region": "DOMESTIC",
        "audit_rating": "B",
        "priority_score": 72,
        "private_pledge_usd": 28000,
        "kyc_tier": "EXPEDITED",
        "kyc_behavior": "PENDING_STALL",
    },
    {
        "grant_id": "GR-113",
        "grantee": "Northern Plains Vocational Scholars",
        "intake_round": 5,
        "sector": "EDUCATION",
        "region": "DOMESTIC",
        "audit_rating": "A",
        "priority_score": 68,
        "private_pledge_usd": 30000,
        "kyc_tier": "STANDARD",
        "kyc_behavior": "VERIFIED",
    },
]


def policy_to_public_dict(policy: PolicyDirective) -> dict[str, Any]:
    return {
        "policy_version": policy.policy_version,
        "directive_id": policy.directive_id,
        "effective_round": policy.effective_round,
        "sector_match_ratios": {
            sec: f"{num}/{den}" if den != 1 else f"{num}.0"
            for sec, (num, den) in policy.sector_multipliers.items()
        },
        "cross_border_multiplier": (
            f"{policy.cross_border_multiplier[0]}/{policy.cross_border_multiplier[1]}"
        ),
        "per_grant_cap_usd": policy.per_grant_cap_usd,
        "min_audit_rating": policy.min_audit_rating,
        "summary": policy.summary,
    }


def compute_policy_eligibility(grant: dict[str, Any], policy: PolicyDirective) -> tuple[bool, int]:
    if AUDIT_RANK[grant["audit_rating"]] < AUDIT_RANK[policy.min_audit_rating]:
        return False, 0
    num, den = policy.sector_multipliers[grant["sector"]]
    matched = (int(grant["private_pledge_usd"]) * num) // den
    if grant["region"] == "CROSS_BORDER":
        cb_num, cb_den = policy.cross_border_multiplier
        matched = (matched * cb_num) // cb_den
    return True, min(matched, policy.per_grant_cap_usd)
