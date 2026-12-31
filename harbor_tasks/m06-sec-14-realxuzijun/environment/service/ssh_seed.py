"""Seed data for m06-sec-14-realxuzijun (Enterprise SSH Bastion Key-Revocation 2PC Sync)."""
from __future__ import annotations

FLEET_ID = "BASTION-KRL-2026-07"
BASTIONS_ONLINE = 12
BASTIONS_TOTAL = 12
KRL_BUNDLE_SIG = "ED25519-KRL-SIG-9027"

PRE_COMMIT_503_KEY = "HOSTKEY-05"
POST_COMMIT_504_KEY = "HOSTKEY-07"
STALE_LOCK_409_KEY = "HOSTKEY-04"

PRE_COMMIT_503_KEYS = ("HOSTKEY-02", "HOSTKEY-05")
POST_COMMIT_504_KEYS = ("HOSTKEY-07", "HOSTKEY-08")
STALE_LOCK_409_KEYS = ("HOSTKEY-01", "HOSTKEY-04")

HOST_KEYS = [
    {
        "key_id": "HOSTKEY-01",
        "bastion_host": "bastion-us-east-01.corp.internal",
        "key_state": "EXPIRED",
        "algorithm": "ssh-ed25519",
        "fingerprint": "SHA256:k9mP1xA2bC3dE4fG5hI6jK7lM8nO9pQ0rS1tU2vW3xY",
    },
    {
        "key_id": "HOSTKEY-02",
        "bastion_host": "bastion-us-west-02.corp.internal",
        "key_state": "COMPROMISED",
        "algorithm": "rsa-sha2-512",
        "fingerprint": "SHA256:z8yX7wV6uT5sR4qP3oN2mL1kJ0iH9gF8eD7cB6aZ5yW",
    },
    {
        "key_id": "HOSTKEY-03",
        "bastion_host": "bastion-breakglass-primary.corp.internal",
        "key_state": "ACTIVE_BREAKGLASS",
        "algorithm": "sk-ssh-ed25519@openssh.com",
        "fingerprint": "SHA256:BRK1a2B3c4D5e6F7g8H9i0J1k2L3m4N5o6P7q8R9s0T",
    },
    {
        "key_id": "HOSTKEY-04",
        "bastion_host": "bastion-eu-central-01.corp.internal",
        "key_state": "EXPIRED",
        "algorithm": "ssh-ed25519",
        "fingerprint": "SHA256:m4N5o6P7q8R9s0T1u2V3w4X5y6Z7a8B9c0D1e2F3g4H",
    },
    {
        "key_id": "HOSTKEY-05",
        "bastion_host": "bastion-ap-south-01.corp.internal",
        "key_state": "COMPROMISED",
        "algorithm": "ecdsa-sha2-nistp384",
        "fingerprint": "SHA256:p9Q8r7S6t5U4v3W2x1Y0z9A8b7C6d5E4f3G2h1I0j9K",
    },
    {
        "key_id": "HOSTKEY-06",
        "bastion_host": "bastion-breakglass-dr.corp.internal",
        "key_state": "ACTIVE_BREAKGLASS",
        "algorithm": "sk-ssh-ed25519@openssh.com",
        "fingerprint": "SHA256:BRK9z8Y7x6W5v4U3t2S1r0Q9p8O7n6M5l4K3j2I1h0G",
    },
    {
        "key_id": "HOSTKEY-07",
        "bastion_host": "bastion-eu-west-03.corp.internal",
        "key_state": "COMPROMISED",
        "algorithm": "ssh-ed25519",
        "fingerprint": "SHA256:d3E4f5G6h7I8j9K0l1M2n3O4p5Q6r7S8t9U0v1W2x3Y",
    },
    {
        "key_id": "HOSTKEY-08",
        "bastion_host": "bastion-us-central-04.corp.internal",
        "key_state": "EXPIRED",
        "algorithm": "rsa-sha2-256",
        "fingerprint": "SHA256:q1W2e3R4t5Y6u7I8o9P0a1S2d3F4g5H6j7K8l9Z0x1C",
    },
]
