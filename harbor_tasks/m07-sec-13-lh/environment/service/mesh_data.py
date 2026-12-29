"""Domain dataset and canonical digest for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish)."""

from __future__ import annotations

import hashlib
import json

CHANGE_REQUEST = "CHG-MESH-2026-4418"
TRUST_DOMAIN = "spiffe://corp.prod.internal"
LEGACY_REVISION = "mtls-pol-2025.09-permissive"
TARGET_REVISION = "mtls-pol-2026.04-strict"
POLICY_SHA256 = "8c4e1f9a2b7d5e3c0a9f6b4d2e8c1a7f5b3d9e0c4a2f8b6d1e3c5a7f9b0d2e4a"
CIPHER_SUITE_PROFILE = "TLS13-STRICT-ECDHE-P384"
DELIVERABLE_FILENAME = "mtls_mesh_seal_report.json"

DRIFTED_NAMESPACE = "ns-kyc-ingest"
RESYNC_TOKEN = "RESYNC-KYC-7741"

NAMESPACES = [
    {"namespace_id": "ns-payments-core", "cluster": "prod-us-east-1", "tier": "critical", "workloads": 14},
    {"namespace_id": "ns-ledger-sync", "cluster": "prod-us-east-1", "tier": "critical", "workloads": 9},
    {"namespace_id": "ns-auth-broker", "cluster": "prod-us-west-2", "tier": "critical", "workloads": 11},
    {"namespace_id": "ns-card-vault", "cluster": "prod-eu-west-1", "tier": "critical", "workloads": 7},
    {"namespace_id": "ns-fraud-scoring", "cluster": "prod-us-west-2", "tier": "high", "workloads": 12},
    {"namespace_id": "ns-settlement-bus", "cluster": "prod-eu-west-1", "tier": "high", "workloads": 8},
    {"namespace_id": "ns-kyc-ingest", "cluster": "prod-ap-south-1", "tier": "high", "workloads": 10},
    {"namespace_id": "ns-audit-relay", "cluster": "prod-ap-south-1", "tier": "standard", "workloads": 6},
]

CHARTER = {
    "change_request": CHANGE_REQUEST,
    "trust_domain": TRUST_DOMAIN,
    "target_revision": TARGET_REVISION,
    "legacy_revision": LEGACY_REVISION,
    "required_mtls_mode": "STRICT",
    "namespace_count": len(NAMESPACES),
    "deliverable_filename": DELIVERABLE_FILENAME,
}

POLICY_BUNDLE = {
    "policy_revision": TARGET_REVISION,
    "trust_domain": TRUST_DOMAIN,
    "policy_sha256": POLICY_SHA256,
    "cipher_suite_profile": CIPHER_SUITE_PROFILE,
    "min_tls_version": "TLSv1.3",
    "peer_auth_mode": "STRICT",
}

SIDECAR_DIAG = {
    "namespace_id": DRIFTED_NAMESPACE,
    "cluster": "prod-ap-south-1",
    "active_revision": LEGACY_REVISION,
    "mtls_mode": "PERMISSIVE",
    "root_cause": "xDS_ACK_TIMEOUT_DURING_SIDECAR_DRAIN",
    "resync_token": RESYNC_TOKEN,
    "remediation_hint": "Invoke mesh-pub resync with the authorized resync_token and re-run drift-readback.",
}


def compute_attestation_hash(ns_revisions: dict[str, str]) -> str:
    canonical = {
        "change_request": CHANGE_REQUEST,
        "trust_domain": TRUST_DOMAIN,
        "policy_revision": TARGET_REVISION,
        "cipher_suite_profile": CIPHER_SUITE_PROFILE,
        "resynced_namespace": DRIFTED_NAMESPACE,
        "resync_token": RESYNC_TOKEN,
        "namespace_revisions": dict(sorted(ns_revisions.items())),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
