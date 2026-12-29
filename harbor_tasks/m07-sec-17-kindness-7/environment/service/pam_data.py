"""Domain dataset and canonical digest for m07-sec-17-kindness-7 (Privileged Access Review Certification)."""

from __future__ import annotations

import hashlib
import json

CAMPAIGN_ID = "PAM-CERT-2026-Q2-SOX"
POLICY_BASELINE = "SOX-ITGC-PAM-v3.4"
DIRECTORY_SNAPSHOT_SHA256 = "7d2b4e6f8a0c1e3d5f7a9b2c4e6f8a0d1b3c5e7f9a2b4d6e8f0a1c3e5b7d9f2a"
DELIVERABLE_FILENAME = "pam_access_certification.json"

LINGERING_ROLE_ID = "ROLE-CI-PROD-DEPLOYER"
LINGERING_SESSION_ID = "SESS-CI-8834-LINGER"
KILL_AUTH_CODE = "TERM-CI8834-AUTH-559"

ROLES = [
    {"role_id": "ROLE-DB-PROD-ADMIN", "owner": "dba-lead@corp.internal", "stale_grants": 2},
    {"role_id": "ROLE-K8S-CLUSTER-ROOT", "owner": "platform-sec@corp.internal", "stale_grants": 3},
    {"role_id": "ROLE-AWS-ORG-BREAKGLASS", "owner": "cloud-iam@corp.internal", "stale_grants": 1},
    {"role_id": "ROLE-VAULT-UNSEAL-OPS", "owner": "crypto-ops@corp.internal", "stale_grants": 1},
    {"role_id": "ROLE-SWIFT-TREASURY-SIGN", "owner": "treasury-sec@corp.internal", "stale_grants": 2},
    {"role_id": "ROLE-CI-PROD-DEPLOYER", "owner": "release-eng@corp.internal", "stale_grants": 4},
    {"role_id": "ROLE-SIEM-SOAR-ADMIN", "owner": "soc-lead@corp.internal", "stale_grants": 1},
    {"role_id": "ROLE-NET-FIREWALL-CORE", "owner": "netsec-ops@corp.internal", "stale_grants": 2},
]

BRIEF = {
    "campaign_id": CAMPAIGN_ID,
    "policy_baseline": POLICY_BASELINE,
    "directory_snapshot_sha256": DIRECTORY_SNAPSHOT_SHA256,
    "role_count": len(ROLES),
    "deliverable_filename": DELIVERABLE_FILENAME,
}

STALE_GRANTS_ROSTER = {
    "campaign_id": CAMPAIGN_ID,
    "directory_snapshot_sha256": DIRECTORY_SNAPSHOT_SHA256,
    "total_stale_grants": sum(r["stale_grants"] for r in ROLES),
    "roles": [{"role_id": r["role_id"], "stale_grants": r["stale_grants"]} for r in ROLES],
}

LINGERING_SESSION_DETAIL = {
    "role_id": LINGERING_ROLE_ID,
    "session_id": LINGERING_SESSION_ID,
    "principal": "contractor-jdoe@corp.internal",
    "protocol": "OIDC-CACHED-ELEVATED-JWT",
    "kill_auth_code": KILL_AUTH_CODE,
    "reason": "CACHED_TOKEN_SURVIVED_GROUP_REVOCATION",
}


def compute_cert_digest(role_revoked_counts: dict[str, int]) -> str:
    canonical = {
        "campaign_id": CAMPAIGN_ID,
        "policy_baseline": POLICY_BASELINE,
        "directory_snapshot_sha256": DIRECTORY_SNAPSHOT_SHA256,
        "cleared_role_id": LINGERING_ROLE_ID,
        "terminated_session_id": LINGERING_SESSION_ID,
        "kill_auth_code": KILL_AUTH_CODE,
        "role_revoked_counts": dict(sorted(role_revoked_counts.items())),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
