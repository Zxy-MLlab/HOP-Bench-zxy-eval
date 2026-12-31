"""Zero-trust X.509 certificate inventory using StrEnum and dataclasses (m06-sec-02)."""
from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any


class CertStatus(enum.StrEnum):
    COMPROMISED = "COMPROMISED"
    VALID = "VALID"


@dataclass(frozen=True)
class CertEntry:
    cert_id: str
    cn: str
    status: CertStatus
    tier: int

    def as_wire(self) -> dict[str, Any]:
        return {
            "cert_id": self.cert_id,
            "cn": self.cn,
            "status": str(self.status),
            "tier": self.tier,
        }


HSM_503_CERT = "CERT-103"
DROP_504_CERT = "CERT-105"
STALE_LOCK_409_CERT = "CERT-107"
PRE_COMMIT_503_CERTS = ("CERT-103", "CERT-104")
POST_COMMIT_504_CERTS = ("CERT-105", "CERT-108")
STALE_LOCK_409_CERTS = ("CERT-101", "CERT-107")
SEAL = "CRL-ZT-M06-02"


def load_cert_inventory() -> tuple[CertEntry, ...]:
    return (
        CertEntry("CERT-101", "edge-tls-01", CertStatus.COMPROMISED, 1),
        CertEntry("CERT-102", "auth-mtls-02", CertStatus.VALID, 1),
        CertEntry("CERT-103", "vpn-gw-03", CertStatus.COMPROMISED, 2),
        CertEntry("CERT-104", "k8s-apiserver-04", CertStatus.COMPROMISED, 1),
        CertEntry("CERT-105", "billing-sign-05", CertStatus.COMPROMISED, 1),
        CertEntry("CERT-106", "cdn-leaf-06", CertStatus.VALID, 3),
        CertEntry("CERT-107", "db-repl-07", CertStatus.COMPROMISED, 2),
        CertEntry("CERT-108", "ci-runner-08", CertStatus.COMPROMISED, 3),
    )


INVENTORY = load_cert_inventory()
CERTS = [item.as_wire() for item in INVENTORY]
