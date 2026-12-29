"""Seed data and cycle quota directives for m04-sec-16-kindness-7."""
from __future__ import annotations

EXPORTABLE_SURCHARGE = 30

PARTITIONS = [
    {"partition_id": "HSM-01", "role": "root-ca-primary", "active_keys": 14, "tier_multiplier": 6, "exportable_keys": 1},
    {"partition_id": "HSM-02", "role": "payments-pin-01", "active_keys": 10, "tier_multiplier": 8, "exportable_keys": 0},
    {"partition_id": "HSM-03", "role": "tls-edge-signing", "active_keys": 16, "tier_multiplier": 5, "exportable_keys": 2},
    {"partition_id": "HSM-04", "role": "code-sign-release", "active_keys": 9, "tier_multiplier": 7, "exportable_keys": 1},
    {"partition_id": "HSM-05", "role": "db-tde-vault", "active_keys": 12, "tier_multiplier": 6, "exportable_keys": 2},
    {"partition_id": "HSM-06", "role": "sso-jwt-issuer", "active_keys": 11, "tier_multiplier": 5, "exportable_keys": 3},
    {"partition_id": "HSM-07", "role": "backup-kek-dr", "active_keys": 8, "tier_multiplier": 4, "exportable_keys": 1},
    {"partition_id": "HSM-08", "role": "legacy-pkcs11-lab", "active_keys": 18, "tier_multiplier": 5, "exportable_keys": 4},
]

DIRECTIVES = {
    "C1": {
        "tag": "HSM_QUOTA_DIRECTIVE",
        "directive_id": "HSM-C1-118",
        "cycle": "C1",
        "partition_id": "HSM-03",
        "action": "ROTATE_PRUNE_KEYS",
        "delta_keys": -4,
        "summary": "Pruned 4 expired RSA-2048 leaf signing keys from tls-edge-signing partition.",
    },
    "C2": {
        "tag": "HSM_QUOTA_DIRECTIVE",
        "directive_id": "HSM-C2-246",
        "cycle": "C2",
        "partition_id": "HSM-05",
        "action": "MARK_EXPORTABLE",
        "delta_exportable": 1,
        "summary": "Enabled wrapped KEK export flag on 1 additional key in db-tde-vault for DR escrow.",
    },
    "C3": {
        "tag": "HSM_QUOTA_DIRECTIVE",
        "directive_id": "HSM-C3-472",
        "cycle": "C3",
        "partition_id": "HSM-08",
        "action": "ZEROIZE_PARTITION",
        "summary": "legacy-pkcs11-lab partition cryptographically zeroized and decommissioned under FIPS audit.",
    },
    "C4": {
        "tag": "HSM_QUOTA_DIRECTIVE",
        "directive_id": "HSM-C4-695",
        "cycle": "C4",
        "partition_id": "HSM-02",
        "action": "UPGRADE_TIER",
        "delta_tier": 2,
        "summary": "payments-pin-01 upgraded to PCI-HSM Level 4 custody tier (+2 tier_multiplier).",
    },
}

ARCHIVE_SEAL = "HSM-KQA-M04-16"
