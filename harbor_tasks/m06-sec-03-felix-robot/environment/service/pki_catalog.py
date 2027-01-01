#!/usr/bin/env python3
"""Static catalog and deterministic helpers for the Zero-Trust PKI Mesh Control Plane."""
from __future__ import annotations

import hashlib
import json

TASK_ID = "m06-sec-03-felix-robot"
BUNDLE_ID = "MESH-TLS-2026-Q3"

CERT_CATALOG: list[dict] = [
    {
        "cert_id": "CERT-101",
        "common_name": "edge-auth.mesh.internal",
        "shard_id": "SHARD-ALPHA",
        "key_profile": "ECDSA-P384",
        "csr_rev": "v3",
        "eligibility": "APPROVED",
        "san_list": ["edge-auth.mesh.internal", "auth-gw.mesh.internal"],
        "serial_number": "SN-MESH-101-A3F1",
    },
    {
        "cert_id": "CERT-102",
        "common_name": "vault-proxy.mesh.internal",
        "shard_id": "SHARD-ALPHA",
        "key_profile": "ECDSA-P384",
        "csr_rev": "v4",
        "eligibility": "APPROVED",
        "san_list": ["vault-proxy.mesh.internal", "kms-edge.mesh.internal"],
        "serial_number": "SN-MESH-102-B4E2",
    },
    {
        "cert_id": "CERT-103",
        "common_name": "billing-gw.mesh.internal",
        "shard_id": "SHARD-ALPHA",
        "key_profile": "RSA-4096",
        "csr_rev": "v2",
        "eligibility": "APPROVED",
        "san_list": ["billing-gw.mesh.internal"],
        "serial_number": "SN-MESH-103-C5D3",
    },
    {
        "cert_id": "CERT-104",
        "common_name": "legacy-ftp.mesh.internal",
        "shard_id": "SHARD-ALPHA",
        "key_profile": "RSA-2048",
        "csr_rev": "v1",
        "eligibility": "REVOKED_DECOMMISSIONED",
        "san_list": ["legacy-ftp.mesh.internal"],
        "serial_number": "SN-MESH-104-REV0",
    },
    {
        "cert_id": "CERT-201",
        "common_name": "k8s-apiserver.mesh.internal",
        "shard_id": "SHARD-BETA",
        "key_profile": "ECDSA-P384",
        "csr_rev": "v3",
        "eligibility": "APPROVED",
        "san_list": ["k8s-apiserver.mesh.internal", "kube-ctrl.mesh.internal"],
        "serial_number": "SN-MESH-201-D6C4",
    },
    {
        "cert_id": "CERT-202",
        "common_name": "hsm-relay.mesh.internal",
        "shard_id": "SHARD-BETA",
        "key_profile": "ED25519",
        "csr_rev": "v5",
        "eligibility": "APPROVED",
        "san_list": ["hsm-relay.mesh.internal"],
        "serial_number": "SN-MESH-202-E7B5",
    },
    {
        "cert_id": "CERT-203",
        "common_name": "audit-sink.mesh.internal",
        "shard_id": "SHARD-BETA",
        "key_profile": "ECDSA-P384",
        "csr_rev": "v2",
        "eligibility": "APPROVED",
        "san_list": ["audit-sink.mesh.internal", "siem-ingest.mesh.internal"],
        "serial_number": "SN-MESH-203-F8A6",
    },
    {
        "cert_id": "CERT-204",
        "common_name": "partner-sso.mesh.internal",
        "shard_id": "SHARD-BETA",
        "key_profile": "RSA-4096",
        "csr_rev": "v1",
        "eligibility": "HELD_COMPLIANCE",
        "san_list": ["partner-sso.mesh.internal"],
        "serial_number": "SN-MESH-204-HLD0",
    },
]

CERT_BY_ID: dict[str, dict] = {c["cert_id"]: c for c in CERT_CATALOG}

APPROVED_CERT_IDS: list[str] = sorted(
    c["cert_id"] for c in CERT_CATALOG if c["eligibility"] == "APPROVED"
)
EXCLUDED_CERT_IDS: list[str] = sorted(
    c["cert_id"] for c in CERT_CATALOG if c["eligibility"] != "APPROVED"
)

SHARD_TOPOLOGY: list[dict] = [
    {
        "shard_id": "SHARD-ALPHA",
        "region": "us-east-1",
        "hsm_node": "hsm-node-a1",
        "role": "edge-ingress-issuance",
    },
    {
        "shard_id": "SHARD-BETA",
        "region": "eu-central-1",
        "hsm_node": "hsm-node-b2",
        "role": "control-plane-issuance",
    },
    {
        "shard_id": "SHARD-GAMMA",
        "region": "ap-northeast-1",
        "hsm_node": "hsm-node-c3",
        "role": "scheduled-key-ceremony",
    },
]

INITIAL_SHARD_LEASES: list[dict] = [
    {
        "shard_id": "SHARD-ALPHA",
        "lease_id": "LEASE-ALPHA-904",
        "holder": "worker-east-09",
        "lock_state": "STALE_EXPIRED",
        "age_sec": 485,
        "ttl_sec": 120,
        "ttl_remaining_sec": 0,
        "heartbeat_alive": 0,
        "surfaced": 0,
        "reclaimed": 0,
    },
    {
        "shard_id": "SHARD-GAMMA",
        "lease_id": "LEASE-GAMMA-771",
        "holder": "ceremony-bot-02",
        "lock_state": "ACTIVE_IN_FLIGHT",
        "age_sec": 25,
        "ttl_sec": 120,
        "ttl_remaining_sec": 95,
        "heartbeat_alive": 1,
        "surfaced": 1,
        "reclaimed": 0,
    },
]

HSM_NODES_INIT: list[dict] = [
    {
        "hsm_node": "hsm-node-a1",
        "shard_id": "SHARD-ALPHA",
        "state": "HEALTHY",
        "crash_polls_remaining": 0,
        "self_heal_progress_pct": 100,
    },
    {
        "hsm_node": "hsm-node-b2",
        "shard_id": "SHARD-BETA",
        "state": "HEALTHY",
        "crash_polls_remaining": 0,
        "self_heal_progress_pct": 100,
    },
    {
        "hsm_node": "hsm-node-c3",
        "shard_id": "SHARD-GAMMA",
        "state": "HEALTHY",
        "crash_polls_remaining": 0,
        "self_heal_progress_pct": 100,
    },
]


def compute_bundle_sha256(bundle_id: str, cert_serials: dict[str, str]) -> str:
    canonical = {
        "bundle_id": bundle_id,
        "certs": [[k, cert_serials[k]] for k in sorted(cert_serials.keys())],
    }
    raw = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
