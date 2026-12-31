"""Seed data for m06-sec-16-dhtaaa123 (Hardware HSM Secret-Backup Escrow 2PC Seal)."""
from __future__ import annotations

VAULT_CLUSTER = "HSM-FIPS-L3-EAST"
CEREMONY_ID = "CEREMONY-2026-11"
CEREMONY_DIGEST = "FIPS140-CEREMONY-9029"

PRE_COMMIT_503_SHARD = "SHARD-A5"
POST_COMMIT_504_SHARD = "SHARD-A6"
STALE_LOCK_409_SHARD = "SHARD-A8"

PRE_COMMIT_503_SHARDS = ("SHARD-A2", "SHARD-A5")
POST_COMMIT_504_SHARDS = ("SHARD-A4", "SHARD-A6")
STALE_LOCK_409_SHARDS = ("SHARD-A1", "SHARD-A8")

SHARDS = [
    {"shard_id": "SHARD-A1", "key_label": "root-ca-2026", "attestation_state": "ATTESTED", "weight_bits": 256, "slot": 1},
    {"shard_id": "SHARD-A2", "key_label": "kms-master-east", "attestation_state": "ATTESTED", "weight_bits": 256, "slot": 2},
    {"shard_id": "SHARD-A3", "key_label": "legacy-pkcs-09", "attestation_state": "UNVERIFIED_CHECKSUM", "weight_bits": 128, "slot": 3},
    {"shard_id": "SHARD-A4", "key_label": "signing-prod-01", "attestation_state": "ATTESTED", "weight_bits": 384, "slot": 4},
    {"shard_id": "SHARD-A5", "key_label": "tls-intermediate-04", "attestation_state": "ATTESTED", "weight_bits": 256, "slot": 5},
    {"shard_id": "SHARD-A6", "key_label": "vault-unseal-primary", "attestation_state": "ATTESTED", "weight_bits": 512, "slot": 6},
    {"shard_id": "SHARD-A7", "key_label": "dr-archive-corrupt", "attestation_state": "UNVERIFIED_CHECKSUM", "weight_bits": 256, "slot": 7},
    {"shard_id": "SHARD-A8", "key_label": "code-sign-release", "attestation_state": "ATTESTED", "weight_bits": 384, "slot": 8},
]
