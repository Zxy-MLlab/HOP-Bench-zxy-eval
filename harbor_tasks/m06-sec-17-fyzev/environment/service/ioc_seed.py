"""Seed data for m06-sec-17-fyzev (SIEM Threat-Intel IOC Feed 2PC Ingestion Recovery)."""
from __future__ import annotations

SIEM_CLUSTER = "SOC-SIEM-PROD-03"
FEED_CYCLE = "CYCLE-2026-12-28"
RULESET_CHECKPOINT = "SIEM-RULESET-CHK-9030"

PRE_COMMIT_503_BUNDLE = "IOC-105"
POST_COMMIT_504_BUNDLE = "IOC-106"
STALE_LOCK_409_BUNDLE = "IOC-108"

PRE_COMMIT_503_BUNDLES = ("IOC-102", "IOC-105")
POST_COMMIT_504_BUNDLES = ("IOC-101", "IOC-105", "IOC-106")
STALE_LOCK_409_BUNDLES = ("IOC-101", "IOC-104", "IOC-108")

BUNDLES = [
    {"bundle_id": "IOC-101", "feed_name": "apt41-c2-domains", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 45, "confidence_score": 96},
    {"bundle_id": "IOC-102", "feed_name": "lockbit-hashes-v4", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 62, "confidence_score": 94},
    {"bundle_id": "IOC-103", "feed_name": "osint-unvetted-paste", "confidence_tier": "UNCORROBORATED_LOW", "indicator_count": 110, "confidence_score": 28},
    {"bundle_id": "IOC-104", "feed_name": "fin7-beacons-ip", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 38, "confidence_score": 91},
    {"bundle_id": "IOC-105", "feed_name": "phish-kit-urls-q4", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 54, "confidence_score": 92},
    {"bundle_id": "IOC-106", "feed_name": "zero-day-yara-pack", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 29, "confidence_score": 98},
    {"bundle_id": "IOC-107", "feed_name": "rumor-forum-dump", "confidence_tier": "UNCORROBORATED_LOW", "indicator_count": 85, "confidence_score": 19},
    {"bundle_id": "IOC-108", "feed_name": "cloud-cred-stealer", "confidence_tier": "VERIFIED_HIGH", "indicator_count": 42, "confidence_score": 93},
]
