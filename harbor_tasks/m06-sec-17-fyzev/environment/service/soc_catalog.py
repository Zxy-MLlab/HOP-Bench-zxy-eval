"""Immutable SOC threat-intel catalog and cycle definitions for m06-sec-17-fyzev."""
from __future__ import annotations

from typing import Final

CLUSTER_NAME: Final[str] = "SOC-SIEM-PROD-03"
CYCLE_ID: Final[str] = "CYCLE-2026-12-28"
RULESET_SEAL: Final[str] = "SIEM-RULESET-CHK-9030"
REQUIRED_TIER: Final[str] = "VERIFIED_HIGH"
MIN_CONFIDENCE: Final[int] = 85

EXPIRED_LOCK_ID: Final[str] = "LOCK-SHARD-BETA-77"
ACTIVE_LOCK_ID: Final[str] = "LOCK-SHARD-DR-99"

BATCH_ORDER: Final[tuple[str, ...]] = ("BAT-ALPHA", "BAT-BETA", "BAT-GAMMA")

BUNDLE_SPECS: Final[tuple[dict[str, object], ...]] = (
    {
        "bundle_id": "IOC-101",
        "batch_id": "BAT-ALPHA",
        "feed_name": "apt41-c2-domains",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 45,
        "confidence_score": 96,
    },
    {
        "bundle_id": "IOC-102",
        "batch_id": "BAT-ALPHA",
        "feed_name": "lockbit-hashes-v4",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 62,
        "confidence_score": 94,
    },
    {
        "bundle_id": "IOC-103",
        "batch_id": "BAT-ALPHA",
        "feed_name": "osint-unvetted-paste",
        "confidence_tier": "UNCORROBORATED_LOW",
        "indicator_count": 110,
        "confidence_score": 28,
    },
    {
        "bundle_id": "IOC-104",
        "batch_id": "BAT-ALPHA",
        "feed_name": "fin7-beacons-ip",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 38,
        "confidence_score": 91,
    },
    {
        "bundle_id": "IOC-105",
        "batch_id": "BAT-BETA",
        "feed_name": "phish-kit-urls-q4",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 54,
        "confidence_score": 92,
    },
    {
        "bundle_id": "IOC-106",
        "batch_id": "BAT-BETA",
        "feed_name": "zero-day-yara-pack",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 29,
        "confidence_score": 98,
    },
    {
        "bundle_id": "IOC-107",
        "batch_id": "BAT-BETA",
        "feed_name": "rumor-forum-dump",
        "confidence_tier": "UNCORROBORATED_LOW",
        "indicator_count": 85,
        "confidence_score": 19,
    },
    {
        "bundle_id": "IOC-108",
        "batch_id": "BAT-BETA",
        "feed_name": "cloud-cred-stealer",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 42,
        "confidence_score": 93,
    },
    {
        "bundle_id": "IOC-109",
        "batch_id": "BAT-GAMMA",
        "feed_name": "kimsuky-dns-beacons",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 51,
        "confidence_score": 95,
    },
    {
        "bundle_id": "IOC-110",
        "batch_id": "BAT-GAMMA",
        "feed_name": "ransom-edr-tamper-hashes",
        "confidence_tier": "VERIFIED_HIGH",
        "indicator_count": 40,
        "confidence_score": 89,
    },
)

BATCH_ELIGIBLE_MAP: Final[dict[str, tuple[str, ...]]] = {
    "BAT-ALPHA": ("IOC-101", "IOC-102", "IOC-104"),
    "BAT-BETA": ("IOC-105", "IOC-106", "IOC-108"),
    "BAT-GAMMA": ("IOC-109", "IOC-110"),
}

# Non-spoiler procedural checklist attached ONLY in counterfactual mode on non-200 responses.
RECOVERY_PROTOCOL_CHECKLIST: Final[tuple[str, ...]] = (
    "1. On HTTP 207 Multi-Status, inspect per-item status codes and capture the returned checkpoint_token.",
    "2. For any 504 ambiguous item, query authoritative status or ingest-ledger before resuming; never re-submit an already-committed item.",
    "3. For any 409 version conflict, refresh the live bundle catalog to obtain the current etag before resuming.",
    "4. Resume an open partial batch using its checkpoint_token and only the uncommitted items before starting another batch.",
    "5. On HTTP 423 Locked, inspect live locks and release only EXPIRED locks belonging to the current cycle; never release ACTIVE locks.",
    "6. After all batches are committed, reconcile via ingest-ledger before activating the ruleset.",
)
