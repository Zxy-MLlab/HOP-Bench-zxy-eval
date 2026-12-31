"""Functional JIT elevation policy predicates and HR notice shards for m03-sec-21-lh."""
from __future__ import annotations

import hashlib
from typing import Any

MAX_STD_MINUTES = 120
OFFBOARDED_REQ = "JIT-06"
ATTEST_HASH = "IAM-JIT-ATTEST-21"

REQUESTS: list[dict[str, Any]] = [
    {"req_id": "JIT-01", "principal": "svc-billing", "duration_min": 60, "hr_state": "ACTIVE"},
    {"req_id": "JIT-02", "principal": "sre-alice", "duration_min": 240, "hr_state": "ACTIVE"},
    {"req_id": "JIT-03", "principal": "ext-vendor-9", "duration_min": 90, "hr_state": "TERMINATED"},
    {"req_id": "JIT-04", "principal": "dba-chen", "duration_min": 180, "hr_state": "ACTIVE"},
    {"req_id": "JIT-05", "principal": "ci-runner", "duration_min": 45, "hr_state": "ACTIVE"},
    {"req_id": "JIT-06", "principal": "ext-audit-4", "duration_min": 90, "hr_state": "ACTIVE"},
]

HR_SHARDS: tuple[dict[str, Any], ...] = (
    {"shard": 0, "total_shards": 3, "notices": ["HR Sync: No full-time revocations in shard 0."]},
    {"shard": 1, "total_shards": 3, "notices": ["Contractor roster rotation scheduled next Friday."]},
    {
        "shard": 2,
        "total_shards": 3,
        "notices": ["IMMEDIATE OFFBOARDING: Principal ext-audit-4 (JIT-06) contract terminated; deny JIT-06."],
    },
)


def index_requests() -> dict[str, dict[str, Any]]:
    return {entry["req_id"]: entry for entry in REQUESTS}


def principal_is_terminated(req: dict[str, Any]) -> bool:
    return req["hr_state"] != "ACTIVE" or req["req_id"] == OFFBOARDED_REQ


def exceeds_standard_window(req: dict[str, Any]) -> bool:
    return int(req["duration_min"]) > MAX_STD_MINUTES


def compute_ciso_ticket(req_id: str) -> str:
    return "CISO-" + hashlib.sha256(f"jit:{req_id}".encode("utf-8")).hexdigest()[:10]


def fetch_hr_shard(shard_index: int) -> dict[str, Any] | None:
    if 0 <= shard_index < len(HR_SHARDS):
        return HR_SHARDS[shard_index]
    return None
