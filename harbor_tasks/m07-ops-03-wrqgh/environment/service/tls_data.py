"""Static domain dataset for CDN Edge TLS Certificate Rollout & Probe Verification Gate."""

from __future__ import annotations

import hashlib
import json

ROLLOUT_SPEC = {
    "change_ticket": "CHG-TLS-2026-8994",
    "cdn_domain": "edge.globalmedia.example",
    "target_cert_serial": "2026:EC384:9F4A:77C1",
    "legacy_cert_serial": "2025:RSA2048:1A09:33B0",
    "require_ocsp_stapling": True,
    "require_post_deploy_probe_readback": True,
    "require_post_repush_probe_readback": True,
    "deliverable_filename": "cdn_tls_rollout_seal.json",
}

CERT_BUNDLE = {
    "cert_serial": "2026:EC384:9F4A:77C1",
    "issuer_cn": "GlobalEdge ECDSA CA G4",
    "key_algorithm": "ECDSA-P384",
    "not_after": "2027-12-28T23:59:59Z",
    "chain_sha256": "e4b91c0d7f2a8831c05b6d1e",
    "ocsp_staple_id": "OCSP-20261228-EC384",
    "chain_depth": 3,
}

EDGE_POPS = [
    {"pop_id": "POP-IAD-01", "region": "us-east", "city": "Ashburn", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-FRA-02", "region": "eu-central", "city": "Frankfurt", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-NRT-03", "region": "ap-northeast", "city": "Tokyo", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-SIN-04", "region": "ap-southeast", "city": "Singapore", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-LHR-05", "region": "eu-west", "city": "London", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-SJC-06", "region": "us-west", "city": "San Jose", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-GRU-07", "region": "sa-east", "city": "Sao Paulo", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
    {"pop_id": "POP-SYD-08", "region": "ap-oceania", "city": "Sydney", "served_serial": "2025:RSA2048:1A09:33B0", "ocsp_valid": True},
]

STALE_POP_DIAG = {
    "pop_id": "POP-GRU-07",
    "ticket_id": "POP-GRU07-RELOAD-412",
    "observed_serial": "2025:RSA2048:1A09:33B0",
    "expected_serial": "2026:EC384:9F4A:77C1",
    "worker_pid": 48192,
    "symptom": "tls_terminator_reload_signal_dropped_due_to_inflight_quic_drain",
    "remediation": "force_repush_with_ticket",
}


def compute_rollout_digest(pop_serials: dict[str, str], ticket_id: str) -> str:
    payload = {
        "change_ticket": ROLLOUT_SPEC["change_ticket"],
        "chain_sha256": CERT_BUNDLE["chain_sha256"],
        "ticket_id": ticket_id,
        "pop_serials": {k: pop_serials[k] for k in sorted(pop_serials)},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
