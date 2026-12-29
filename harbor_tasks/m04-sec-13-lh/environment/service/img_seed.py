"""Seed data and sprint waiver directives for m04-sec-13-lh."""
from __future__ import annotations

LAYER_WEIGHT = 18

REPOS = [
    {"repo_id": "IMG-01", "registry": "aws-ecr/checkout-api", "critical_cves": 4, "waiver_days": 14, "unpatched_layers": 3},
    {"repo_id": "IMG-02", "registry": "gcp-gar/auth-gateway", "critical_cves": 3, "waiver_days": 10, "unpatched_layers": 2},
    {"repo_id": "IMG-03", "registry": "azure-acr/ledger-worker", "critical_cves": 5, "waiver_days": 12, "unpatched_layers": 4},
    {"repo_id": "IMG-04", "registry": "aws-ecr/search-indexer", "critical_cves": 2, "waiver_days": 20, "unpatched_layers": 1},
    {"repo_id": "IMG-05", "registry": "gcp-gar/telemetry-ingest", "critical_cves": 6, "waiver_days": 8, "unpatched_layers": 5},
    {"repo_id": "IMG-06", "registry": "azure-acr/billing-cron", "critical_cves": 3, "waiver_days": 15, "unpatched_layers": 2},
    {"repo_id": "IMG-07", "registry": "aws-ecr/legacy-soap", "critical_cves": 9, "waiver_days": 30, "unpatched_layers": 7},
    {"repo_id": "IMG-08", "registry": "gcp-gar/ml-scorer", "critical_cves": 4, "waiver_days": 11, "unpatched_layers": 3},
]

DIRECTIVES = {
    "SP1": {
        "tag": "WAIVER_DIRECTIVE",
        "waiver_id": "WVR-SP1-204",
        "sprint": "SP1",
        "repo_id": "IMG-03",
        "action": "EXTEND_WAIVER",
        "delta_days": 6,
        "summary": "Extended OpenSSL remediation waiver on azure-acr/ledger-worker by 6 days pending upstream Alpine rebuild.",
    },
    "SP2": {
        "tag": "WAIVER_DIRECTIVE",
        "waiver_id": "WVR-SP2-318",
        "sprint": "SP2",
        "repo_id": "IMG-05",
        "action": "PATCH_CRITICAL",
        "delta_cves": -2,
        "summary": "Rebuilt gcp-gar/telemetry-ingest on distroless base closing 2 critical CVEs.",
    },
    "SP3": {
        "tag": "WAIVER_DIRECTIVE",
        "waiver_id": "WVR-SP3-511",
        "sprint": "SP3",
        "repo_id": "IMG-07",
        "action": "ARCHIVE_REPO",
        "summary": "aws-ecr/legacy-soap retired from production clusters and moved to read-only archive.",
    },
    "SP4": {
        "tag": "WAIVER_DIRECTIVE",
        "waiver_id": "WVR-SP4-729",
        "sprint": "SP4",
        "repo_id": "IMG-01",
        "action": "ADD_UNPATCHED_LAYER",
        "delta_layers": 2,
        "summary": "Two unpatched glibc/zlib base layers flagged in aws-ecr/checkout-api release image.",
    },
}

AUDIT_SEAL = "IMG-WVR-M04-13"
