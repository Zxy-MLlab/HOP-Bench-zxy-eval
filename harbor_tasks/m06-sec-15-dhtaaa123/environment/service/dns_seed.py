"""Seed data for m06-sec-15-dhtaaa123 (Cloud DNSSEC Zone-Key Rollover 2PC Publication)."""
from __future__ import annotations

REGISTRY_BATCH = "REG-EDGE-2026-Q4"
ROLLOVER_WINDOW = "ROLL-2026-W48"
ROLLOVER_ATTESTATION = "DNSSEC-ATTEST-9028"

PRE_COMMIT_503_ZONE = "ZONE-05"
POST_COMMIT_504_ZONE = "ZONE-06"

ZONES = [
    {
        "zone_id": "ZONE-01",
        "fqdn": "payments.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP256SHA256",
        "ttl_sec": 3600,
        "ds_records": 2,
    },
    {
        "zone_id": "ZONE-02",
        "fqdn": "auth.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP256SHA256",
        "ttl_sec": 1800,
        "ds_records": 2,
    },
    {
        "zone_id": "ZONE-03",
        "fqdn": "legacy-bank.auroracloud.net",
        "rollover_status": "REGISTRAR_LOCKED",
        "algorithm": "RSASHA256",
        "ttl_sec": 7200,
        "ds_records": 1,
    },
    {
        "zone_id": "ZONE-04",
        "fqdn": "api.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP384SHA384",
        "ttl_sec": 3600,
        "ds_records": 2,
    },
    {
        "zone_id": "ZONE-05",
        "fqdn": "cdn-eu.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP256SHA256",
        "ttl_sec": 900,
        "ds_records": 3,
    },
    {
        "zone_id": "ZONE-06",
        "fqdn": "vault.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP384SHA384",
        "ttl_sec": 1800,
        "ds_records": 2,
    },
    {
        "zone_id": "ZONE-07",
        "fqdn": "gov-portal.auroracloud.net",
        "rollover_status": "REGISTRAR_LOCKED",
        "algorithm": "RSASHA256",
        "ttl_sec": 14400,
        "ds_records": 1,
    },
    {
        "zone_id": "ZONE-08",
        "fqdn": "telemetry.auroracloud.net",
        "rollover_status": "ELIGIBLE",
        "algorithm": "ECDSAP256SHA256",
        "ttl_sec": 3600,
        "ds_records": 1,
    },
]
