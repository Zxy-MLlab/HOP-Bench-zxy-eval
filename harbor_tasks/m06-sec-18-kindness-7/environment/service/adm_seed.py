"""Seed data for m06-sec-18-kindness-7 (Container Runtime Admission-Policy 2PC Push Recovery)."""
from __future__ import annotations

CLUSTER_MESH = "K8S-PROD-MESH-09"
ROLLOUT_ID = "PUSH-2026-R18"
ROLLOUT_LOCK_TOKEN = "K8S-ADM-LOCK-9031"

PRE_COMMIT_503_POLICY = "POL-05"
POST_COMMIT_504_POLICY = "POL-06"

POLICIES = [
    {"policy_id": "POL-01", "policy_name": "deny-privileged-pods", "validation_status": "STAGED_VALID", "rule_count": 14, "namespace_scope": "prod-core"},
    {"policy_id": "POL-02", "policy_name": "require-signed-images", "validation_status": "STAGED_VALID", "rule_count": 9, "namespace_scope": "prod-edge"},
    {"policy_id": "POL-03", "policy_name": "broken-rego-egress", "validation_status": "SYNTAX_INVALID", "rule_count": 6, "namespace_scope": "prod-dmz"},
    {"policy_id": "POL-04", "policy_name": "enforce-seccomp-runtime", "validation_status": "STAGED_VALID", "rule_count": 12, "namespace_scope": "prod-core"},
    {"policy_id": "POL-05", "policy_name": "restrict-hostpath-mounts", "validation_status": "STAGED_VALID", "rule_count": 11, "namespace_scope": "prod-data"},
    {"policy_id": "POL-06", "policy_name": "block-root-uid-exec", "validation_status": "STAGED_VALID", "rule_count": 16, "namespace_scope": "prod-all"},
    {"policy_id": "POL-07", "policy_name": "malformed-cel-quota", "validation_status": "SYNTAX_INVALID", "rule_count": 5, "namespace_scope": "prod-batch"},
    {"policy_id": "POL-08", "policy_name": "audit-capabilities-drop", "validation_status": "STAGED_VALID", "rule_count": 8, "namespace_scope": "prod-edge"},
]
