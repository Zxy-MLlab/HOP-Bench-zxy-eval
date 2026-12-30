"""Domain dataset and canonical digest for m07-sec-15-wrqgh (SIEM Detection Rule Deployment Gate)."""

from __future__ import annotations

import hashlib
import json

RELEASE_ID = "SIEM-REL-2026-Q2-19"
RULESET_VERSION = "sigma-pack-v4.12.0"
LEGACY_VERSION = "sigma-pack-v4.11.2"
CORPUS_ID = "REPLAY-CORPUS-2026-04B"
PACK_SHA256 = "3f7a9c1e5b2d8f0a4c6e9b1d3f5a7c8e0b2d4f6a8c1e3b5d7f9a0c2e4b6d8f1a"
DELIVERABLE_FILENAME = "siem_release_seal.json"

FAILED_RULE_ID = "DET-EDR-05"
PATCH_ID = "PATCH-EDR05-SYSMON15-908"
QUERY_FINGERPRINT = "sha256:edr05-sysmon15-fixed-441b"

RULES = [
    {"rule_id": "DET-IAM-01", "title": "Kerberoasting TGS Anomaly", "severity": "critical", "expected_alerts": 4},
    {"rule_id": "DET-IAM-02", "title": "STS AssumeRole Privilege Escalation", "severity": "critical", "expected_alerts": 3},
    {"rule_id": "DET-NET-03", "title": "DNS Tunneling Entropy Spike", "severity": "high", "expected_alerts": 5},
    {"rule_id": "DET-NET-04", "title": "C2 Beaconing Jitter Signature", "severity": "high", "expected_alerts": 2},
    {"rule_id": "DET-EDR-05", "title": "LSASS Credential Dump Handle Open", "severity": "critical", "expected_alerts": 3},
    {"rule_id": "DET-EDR-06", "title": "Unsigned Driver Load in System32", "severity": "high", "expected_alerts": 2},
    {"rule_id": "DET-CLD-07", "title": "S3 Bucket Policy Public Exposure", "severity": "high", "expected_alerts": 4},
    {"rule_id": "DET-CLD-08", "title": "KMS Key Deletion Scheduled", "severity": "critical", "expected_alerts": 1},
]

POLICY = {
    "release_id": RELEASE_ID,
    "ruleset_version": RULESET_VERSION,
    "legacy_version": LEGACY_VERSION,
    "pack_sha256": PACK_SHA256,
    "corpus_id": CORPUS_ID,
    "rule_count": len(RULES),
    "deliverable_filename": DELIVERABLE_FILENAME,
}

REPLAY_CORPUS = {
    "corpus_id": CORPUS_ID,
    "ruleset_version": RULESET_VERSION,
    "fixture_events": 12480,
    "attack_scenarios": 8,
    "normalized_schema": "sysmon-v15-ocsf-1.3",
}

FAILED_RULE_TRACE = {
    "rule_id": FAILED_RULE_ID,
    "alerts_fired": 0,
    "expected_alerts": 3,
    "failure_reason": "SCHEMA_FIELD_MISMATCH_TARGETIMAGE_VS_TARGET_PROCESS_PATH",
    "patch_id": PATCH_ID,
    "query_fingerprint": QUERY_FINGERPRINT,
    "remediation": "Submit POST /siem/v1/patch-rule with rule_id, patch_id, and query_fingerprint, then re-check /siem/v1/alert-readback.",
}


def compute_release_digest(rule_alert_counts: dict[str, int]) -> str:
    canonical = {
        "release_id": RELEASE_ID,
        "ruleset_version": RULESET_VERSION,
        "corpus_id": CORPUS_ID,
        "patched_rule_id": FAILED_RULE_ID,
        "patch_id": PATCH_ID,
        "query_fingerprint": QUERY_FINGERPRINT,
        "rule_alert_counts": dict(sorted(rule_alert_counts.items())),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
