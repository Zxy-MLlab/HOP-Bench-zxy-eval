"""Hardware KMS/HSM vault catalog and custody policy constants for m03-sec-23-lh."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Final

TASK_ID: Final[str] = "m03-sec-23-lh"
ADVISORY_REF: Final[str] = "HSM-2026-Q4"
CEREMONY_SEAL_CODE: Final[str] = "HSM-CEREMONY-23-SEALED"
CUSTODY_LEASE_SCOPE: Final[str] = "kms:custody:hsm"
CEREMONY_SEAL_SCOPE: Final[str] = "kms:ceremony:seal"
ELEVATION_TOKEN_VALUE: Final[str] = "HSM-ELEV-23-QUORUM"


@dataclass(frozen=True, slots=True)
class KeySpec:
    key_id: str
    algorithm: str
    key_bits: int
    slot_id: str
    custody_tier: str  # "OPERATIONAL" | "HARDWARE_ROOT"
    hardware_bound: bool
    initial_version: int

    @property
    def pubkey_fingerprint(self) -> str:
        raw = f"{TASK_ID}:{self.key_id}:{self.slot_id}:{self.algorithm}:{self.key_bits}"
        return "fp:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class QuorumOfficer:
    officer_id: str
    role: str
    clearance: str


@dataclass(frozen=True, slots=True)
class TamperAlert:
    key_id: str
    slot_id: str
    alert_code: str
    detected_utc: str


KEY_CATALOG: Final[tuple[KeySpec, ...]] = (
    KeySpec("HSM-KEK-01", "AES-256-GCM", 256, "SLOT-A1", "OPERATIONAL", False, 3),
    KeySpec("HSM-KEK-02", "AES-256-GCM", 256, "SLOT-A2", "OPERATIONAL", False, 4),
    KeySpec("HSM-DEK-03", "ECDSA-P384", 384, "SLOT-B1", "OPERATIONAL", False, 2),
    KeySpec("HSM-ROOT-04", "RSA-4096-PSS", 4096, "SLOT-H0", "HARDWARE_ROOT", True, 1),
    KeySpec("HSM-SIGN-05", "ED25519", 256, "SLOT-B2", "OPERATIONAL", False, 5),
    KeySpec("HSM-ROOT-06", "ECDSA-P384", 384, "SLOT-H1", "HARDWARE_ROOT", True, 1),
    KeySpec("HSM-WRAP-07", "RSA-4096-PSS", 4096, "SLOT-C1", "OPERATIONAL", False, 1),
)

KEY_BY_ID: Final[dict[str, KeySpec]] = {spec.key_id: spec for spec in KEY_CATALOG}

QUORUM_ROSTER: Final[dict[str, QuorumOfficer]] = {
    "OFFICER-ALPHA": QuorumOfficer("OFFICER-ALPHA", "CRYPTO_AUDITOR", "FIPS-L3"),
    "OFFICER-BRAVO": QuorumOfficer("OFFICER-BRAVO", "HSM_CUSTODIAN", "FIPS-L3"),
    "OFFICER-CHARLIE": QuorumOfficer("OFFICER-CHARLIE", "SECURITY_OFFICER", "FIPS-L3"),
}

TAMPER_ALERTS: Final[dict[str, TamperAlert]] = {
    "HSM-KEK-02": TamperAlert("HSM-KEK-02", "SLOT-A2", "MESH_TAMPER_TRIP", "2026-10-14T02:11:09Z"),
    "HSM-WRAP-07": TamperAlert("HSM-WRAP-07", "SLOT-C1", "VOLTAGE_GLITCH_DETECTED", "2026-10-14T02:14:42Z"),
}


def compute_ceremony_digest(elevation_token: str) -> str:
    payload = f"{elevation_token}:{TASK_ID}:seal".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def compute_attestation_digest(key_id: str, pubkey_fingerprint: str) -> str:
    payload = f"{TASK_ID}:attest:{key_id}:{pubkey_fingerprint}".encode("utf-8")
    return "att:" + hashlib.sha256(payload).hexdigest()[:20]
