"""Domain seed catalog for m06-sec-15-dhtaaa123 (DNSSEC ZSK/DS Rollover INC-9028)."""
from __future__ import annotations

from dataclasses import dataclass

TICKET_ID = "INC-9028"
REGISTRY_BATCH = "REG-EDGE-2026-Q4"
ROLLOVER_WINDOW = "ROLL-2026-W48"
ROLLOVER_ATTESTATION = "DNSSEC-ATTEST-9028"

# Fault choreography zones (active when fault injection is enabled)
DIRTY_503_ONCE_ZONES = frozenset({"ZONE-01"})
DIRTY_503_DOUBLE_ZONES = frozenset({"ZONE-02"})
DIRTY_503_DRIFT_ZONES = frozenset({"ZONE-05"})
ALL_503_ZONES = DIRTY_503_ONCE_ZONES | DIRTY_503_DOUBLE_ZONES | DIRTY_503_DRIFT_ZONES
POST_COMMIT_504_ZONES = frozenset({"ZONE-06"})
EXPIRED_LOCK_ZONE = "ZONE-04"
CLEAN_ELIGIBLE_ZONES = frozenset({"ZONE-08"})

EXPIRED_CRASH_LOCK_ID = "LOCK-EPP-9028-Z04"
ACTIVE_DECOY_LOCK_ID = "LOCK-EPP-9011-ACT"


@dataclass(frozen=True)
class ZoneSpec:
    zone_id: str
    fqdn: str
    rollover_status: str
    algorithm: str
    ttl_sec: int
    ds_records: int
    initial_etag: str = "v1"


ZONE_SPECS: tuple[ZoneSpec, ...] = (
    ZoneSpec("ZONE-01", "payments.auroracloud.net", "ELIGIBLE", "ECDSAP256SHA256", 3600, 2),
    ZoneSpec("ZONE-02", "auth.auroracloud.net", "ELIGIBLE", "ECDSAP256SHA256", 1800, 2),
    ZoneSpec("ZONE-03", "legacy-bank.auroracloud.net", "REGISTRAR_LOCKED", "RSASHA256", 7200, 1),
    ZoneSpec("ZONE-04", "api.auroracloud.net", "ELIGIBLE", "ECDSAP384SHA384", 3600, 2),
    ZoneSpec("ZONE-05", "cdn-eu.auroracloud.net", "ELIGIBLE", "ECDSAP256SHA256", 900, 3),
    ZoneSpec("ZONE-06", "vault.auroracloud.net", "ELIGIBLE", "ECDSAP384SHA384", 1800, 2),
    ZoneSpec("ZONE-07", "gov-portal.auroracloud.net", "REGISTRAR_LOCKED", "RSASHA256", 14400, 1),
    ZoneSpec("ZONE-08", "telemetry.auroracloud.net", "ELIGIBLE", "ECDSAP256SHA256", 3600, 1),
)

SEED_LOCKS: tuple[dict[str, object], ...] = (
    {
        "lock_id": EXPIRED_CRASH_LOCK_ID,
        "zone_id": EXPIRED_LOCK_ZONE,
        "registry_batch": REGISTRY_BATCH,
        "lock_state": "EXPIRED_CRASH_LOCK",
        "holder": "shift-47-worker",
        "lease_expired": 1,
    },
    {
        "lock_id": ACTIVE_DECOY_LOCK_ID,
        "zone_id": "ZONE-09-EXT",
        "registry_batch": "REG-CORE-2026-Q4",
        "lock_state": "ACTIVE_LEASE",
        "holder": "prod-ksk-daemon",
        "lease_expired": 0,
    },
)
