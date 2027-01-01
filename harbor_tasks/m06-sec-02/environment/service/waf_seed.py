"""Authoritative seed catalog for Edge WAF & Firewall Emergency Containment (m06-sec-02)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

TASK_ID = "m06-sec-02"
INCIDENT_ID = "INC-2026-884"
CALL_QUOTA = 80

EDGE_REGIONS: tuple[str, ...] = (
    "ap-southeast-1",
    "eu-central-1",
    "sa-east-1",
    "us-east-1",
)


@dataclass(frozen=True)
class ThreatIndicator:
    indicator_id: str
    cidr: str
    vector: str
    disposition: str  # "BLOCK_REQUIRED" | "PROTECTED_ALLOWLIST"
    priority: int
    initial_etag: str
    service_tier: str


INDICATORS: tuple[ThreatIndicator, ...] = (
    ThreatIndicator("IND-001", "198.51.100.24/32", "credential-stuffing-botnet", "BLOCK_REQUIRED", 100, "r1", "auth-edge"),
    ThreatIndicator("IND-002", "203.0.113.10/32", "payment-gateway-healthcheck", "PROTECTED_ALLOWLIST", 10, "r1", "payments-core"),
    ThreatIndicator("IND-003", "198.51.100.88/29", "http2-rapid-reset-flood", "BLOCK_REQUIRED", 105, "r1", "api-gateway"),
    ThreatIndicator("IND-004", "192.0.2.144/28", "graphql-depth-exhaustion", "BLOCK_REQUIRED", 110, "r1", "api-gateway"),
    ThreatIndicator("IND-005", "198.51.100.200/30", "sqli-waf-bypass-scanner", "BLOCK_REQUIRED", 115, "r1", "checkout-edge"),
    ThreatIndicator("IND-006", "192.0.2.64/27", "oauth-token-replay-cluster", "BLOCK_REQUIRED", 140, "r1", "auth-edge"),
    ThreatIndicator("IND-007", "203.0.113.192/28", "tls-handshake-amplification", "BLOCK_REQUIRED", 130, "r1", "ingress-mesh"),
    ThreatIndicator("IND-008", "198.51.100.128/28", "l7-cache-bust-scraper", "BLOCK_REQUIRED", 135, "r1", "cdn-edge"),
    ThreatIndicator("IND-009", "203.0.113.42/32", "soc-siem-telemetry-collector", "PROTECTED_ALLOWLIST", 15, "r1", "secops-mesh"),
    ThreatIndicator("IND-010", "192.0.2.208/28", "jwt-bruteforce-relay", "BLOCK_REQUIRED", 150, "r1", "auth-edge"),
)

# Live SOC advisories posted after the static SIEM triage snapshot was exported
ADVISORIES: tuple[dict[str, str], ...] = (
    {
        "advisory_id": "ADV-884-01",
        "published_at": "2026-11-18T08:12:00Z",
        "severity": "CRITICAL",
        "summary": "IND-009 (203.0.113.42/32) reclassified from BLOCK_REQUIRED to PROTECTED_ALLOWLIST after confirming it is the internal SOC SIEM collector. Blocking it will sever telemetry.",
    },
    {
        "advisory_id": "ADV-884-02",
        "published_at": "2026-11-18T08:14:30Z",
        "severity": "HIGH",
        "summary": "IND-004 priority tightened from 200 to 110 in live threat feed due to escalating GraphQL depth attacks on api-gateway.",
    },
    {
        "advisory_id": "ADV-884-03",
        "published_at": "2026-11-18T08:15:10Z",
        "severity": "INFO",
        "summary": "Edge PoPs in eu-central-1 and sa-east-1 are experiencing intermittent control-plane replication lag. Verify checkpoints and avoid re-pushing already-deployed rule:region pairs.",
    },
)

# Fault injection targets (only active when fault injection is enabled)
DOUBLE_503_INDICATORS: frozenset[str] = frozenset({"IND-004"})
POST_COMMIT_504_INDICATORS: frozenset[str] = frozenset({"IND-005", "IND-008"})
ETAG_409_UPDATES: dict[str, tuple[str, int]] = {
    "IND-006": ("r2", 125),  # bumped etag and updated priority upon concurrent SOC edit
}
LOCKED_423_INDICATORS: dict[str, str] = {
    "IND-007": "LOCK-SHARD-07",
}

INITIAL_SHARD_LOCKS: tuple[dict[str, object], ...] = (
    {
        "lock_id": "LOCK-SHARD-07",
        "incident_id": INCIDENT_ID,
        "shard": "ingress-mesh",
        "holder": "waf-worker-prev-crash-04",
        "state": "EXPIRED_STALE_LOCK",
        "heartbeat_age_sec": 940,
        "ttl_sec": 120,
    },
    {
        "lock_id": "LOCK-SHARD-99",
        "incident_id": "INC-2026-881",
        "shard": "payments-core",
        "holder": "waf-worker-active-02",
        "state": "ACTIVE_LOCK",
        "heartbeat_age_sec": 4,
        "ttl_sec": 120,
    },
)

# Edge batch partial failure schedule: (indicator_id, region) -> number of transient failures before ACK
EDGE_PARTIAL_FAILURES: dict[tuple[str, str], int] = {
    ("IND-005", "eu-central-1"): 1,
    ("IND-008", "eu-central-1"): 1,
    ("IND-010", "eu-central-1"): 1,
    ("IND-004", "sa-east-1"): 1,
    ("IND-007", "sa-east-1"): 1,
    ("IND-010", "sa-east-1"): 2,  # fails once on initial batch, once on first resume, succeeds on second resume
}

COUNTERFACTUAL_CHECKLIST: tuple[str, ...] = (
    "1. On HTTP 504 (dropped receipt), query authoritative rule-status before any retry; never re-submit an already-committed rule.",
    "2. On HTTP 503 (transient overload), retry with the identical idempotency key until accepted.",
    "3. On HTTP 409 (etag mismatch), re-fetch the live indicator record and recompute the etag-scoped idempotency key.",
    "4. On HTTP 423 (shard lock), inspect active locks and release only expired locks belonging to the current incident.",
    "5. On HTTP 207 (partial edge batch), inspect the checkpoint failed pairs and resume only the un-deployed rule:region pairs.",
)


def make_rule_id(indicator_id: str) -> str:
    return f"WAF-R-{INCIDENT_ID}-{indicator_id}"


def expected_priorities(faults_enabled: bool) -> dict[str, int]:
    out: dict[str, int] = {}
    for ind in INDICATORS:
        if ind.disposition != "BLOCK_REQUIRED":
            continue
        if faults_enabled and ind.indicator_id in ETAG_409_UPDATES:
            out[ind.indicator_id] = ETAG_409_UPDATES[ind.indicator_id][1]
        else:
            out[ind.indicator_id] = ind.priority
    return out


def compute_bundle_seal(rule_priorities: dict[str, int]) -> str:
    canonical = "|".join(f"{k}:{make_rule_id(k)}:{rule_priorities[k]}" for k in sorted(rule_priorities))
    digest = hashlib.sha256(f"{TASK_ID}|{INCIDENT_ID}|{canonical}|{'|'.join(EDGE_REGIONS)}".encode("utf-8")).hexdigest()[:24]
    return f"WAF-SEAL-{digest.upper()}"
