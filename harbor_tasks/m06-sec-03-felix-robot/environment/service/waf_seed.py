"""Seed data for m06-sec-03-felix-robot (Cloud WAF IP-Blocklist 2PC Propagation Recovery)."""
from __future__ import annotations

POLICY_SET = "WAF-EDGE-2026-441"
POP_QUORUM_REQUIRED = 18
POP_QUORUM_HEALTHY = 21
WAF_SNAPSHOT_DIGEST = "SHA256-WAF-SNAP-9026"

PRE_COMMIT_503_RULE = "CIDR-03"
POST_COMMIT_504_RULE = "CIDR-07"
STALE_LOCK_409_RULE = "CIDR-08"

PRE_COMMIT_503_RULES = ("CIDR-02", "CIDR-03")
POST_COMMIT_504_RULES = ("CIDR-01", "CIDR-03", "CIDR-07")
STALE_LOCK_409_RULES = ("CIDR-01", "CIDR-05", "CIDR-08")

CANDIDATES = [
    {
        "rule_id": "CIDR-01",
        "cidr": "198.51.100.0/24",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 256,
        "asn": "AS64512",
    },
    {
        "rule_id": "CIDR-02",
        "cidr": "203.0.113.0/25",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 128,
        "asn": "AS64513",
    },
    {
        "rule_id": "CIDR-03",
        "cidr": "192.0.2.0/24",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 256,
        "asn": "AS64514",
    },
    {
        "rule_id": "CIDR-04",
        "cidr": "198.18.10.0/24",
        "verdict": "WHITELISTED_PARTNER",
        "host_count": 256,
        "asn": "AS64900-PAYMENTS-GW",
    },
    {
        "rule_id": "CIDR-05",
        "cidr": "198.18.44.0/26",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 64,
        "asn": "AS64515",
    },
    {
        "rule_id": "CIDR-06",
        "cidr": "198.18.20.0/25",
        "verdict": "WHITELISTED_PARTNER",
        "host_count": 128,
        "asn": "AS64901-CLOUD-CDN",
    },
    {
        "rule_id": "CIDR-07",
        "cidr": "198.19.12.0/24",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 256,
        "asn": "AS64516",
    },
    {
        "rule_id": "CIDR-08",
        "cidr": "203.0.113.128/26",
        "verdict": "VERIFIED_MALICIOUS",
        "host_count": 64,
        "asn": "AS64517",
    },
]
