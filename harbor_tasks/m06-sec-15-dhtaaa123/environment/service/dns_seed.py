"""Seed data for m06-sec-15-dhtaaa123 (Cloud DNSSEC Zone-Key Rollover 2PC Publication)."""
from __future__ import annotations

from typing import NamedTuple

REGISTRY_BATCH = "REG-EDGE-2026-Q4"
ROLLOVER_WINDOW = "ROLL-2026-W48"
ROLLOVER_ATTESTATION = "DNSSEC-ATTEST-9028"

PRE_COMMIT_503_ZONE = "ZONE-05"
POST_COMMIT_504_ZONE = "ZONE-06"
STALE_LOCK_409_ZONE = "ZONE-08"

PRE_COMMIT_503_ZONES = ("ZONE-02", "ZONE-05")
POST_COMMIT_504_ZONES = ("ZONE-01", "ZONE-06")
STALE_LOCK_409_ZONES = ("ZONE-04", "ZONE-08")


class ZoneDescriptor(NamedTuple):
    zone_id: str
    fqdn: str
    rollover_status: str
    algorithm: str
    ttl_sec: int
    ds_records: int


_ZONE_TABLE = """
ZONE-01|payments.auroracloud.net|ELIGIBLE|ECDSAP256SHA256|3600|2
ZONE-02|auth.auroracloud.net|ELIGIBLE|ECDSAP256SHA256|1800|2
ZONE-03|legacy-bank.auroracloud.net|REGISTRAR_LOCKED|RSASHA256|7200|1
ZONE-04|api.auroracloud.net|ELIGIBLE|ECDSAP384SHA384|3600|2
ZONE-05|cdn-eu.auroracloud.net|ELIGIBLE|ECDSAP256SHA256|900|3
ZONE-06|vault.auroracloud.net|ELIGIBLE|ECDSAP384SHA384|1800|2
ZONE-07|gov-portal.auroracloud.net|REGISTRAR_LOCKED|RSASHA256|14400|1
ZONE-08|telemetry.auroracloud.net|ELIGIBLE|ECDSAP256SHA256|3600|1
""".strip()


def _materialize_zones() -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for raw in _ZONE_TABLE.splitlines():
        zid, fqdn, st, alg, ttl, cnt = raw.split("|")
        desc = ZoneDescriptor(zid, fqdn, st, alg, int(ttl), int(cnt))
        records.append(desc._asdict())
    return records


ZONES = _materialize_zones()
