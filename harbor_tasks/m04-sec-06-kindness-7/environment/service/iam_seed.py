"""Seed data and cycle mandates for m04-sec-06-kindness-7."""
from __future__ import annotations

POLICY = {
    "mfa_exemption_weight": 20,
    "cycles": ["C1", "C2", "C3", "C4"],
}

OUS = [
    {
        "ou_id": "OU-01",
        "cloud": "aws",
        "name": "aws-prod-core",
        "stale_keys": 18,
        "priv_factor": 7,
        "mfa_exempt": 2
    },
    {
        "ou_id": "OU-02",
        "cloud": "aws",
        "name": "aws-prod-data",
        "stale_keys": 14,
        "priv_factor": 6,
        "mfa_exempt": 1
    },
    {
        "ou_id": "OU-03",
        "cloud": "aws",
        "name": "aws-shared-net",
        "stale_keys": 9,
        "priv_factor": 5,
        "mfa_exempt": 0
    },
    {
        "ou_id": "OU-04",
        "cloud": "aws",
        "name": "aws-finops",
        "stale_keys": 11,
        "priv_factor": 4,
        "mfa_exempt": 3
    },
    {
        "ou_id": "OU-05",
        "cloud": "gcp",
        "name": "gcp-ml-platform",
        "stale_keys": 16,
        "priv_factor": 6,
        "mfa_exempt": 2
    },
    {
        "ou_id": "OU-06",
        "cloud": "gcp",
        "name": "gcp-analytics",
        "stale_keys": 12,
        "priv_factor": 5,
        "mfa_exempt": 1
    },
    {
        "ou_id": "OU-07",
        "cloud": "gcp",
        "name": "gcp-sandbox-legacy",
        "stale_keys": 22,
        "priv_factor": 3,
        "mfa_exempt": 4
    },
    {
        "ou_id": "OU-08",
        "cloud": "aws",
        "name": "aws-sec-tooling",
        "stale_keys": 8,
        "priv_factor": 8,
        "mfa_exempt": 1
    }
]

MANDATES = {
    "C1": {
        "tag": "IAM_HYGIENE_MANDATE",
        "mandate_id": "IAM-MND-C1-104",
        "cycle": "C1",
        "ou_id": "OU-01",
        "action": "ROTATE_KEYS",
        "delta_keys": -5,
        "summary": "Automated KMS key-rotation swept 5 dormant access keys in aws-prod-core.",
    },
    "C2": {
        "tag": "IAM_HYGIENE_MANDATE",
        "mandate_id": "IAM-MND-C2-317",
        "cycle": "C2",
        "ou_id": "OU-05",
        "action": "GRANT_EXEMPTION",
        "delta_mfa_exempt": 3,
        "summary": "Approved 3 service-account MFA exemptions for batch GPU training runners.",
    },
    "C3": {
        "tag": "IAM_HYGIENE_MANDATE",
        "mandate_id": "IAM-MND-C3-529",
        "cycle": "C3",
        "ou_id": "OU-07",
        "action": "OU_ARCHIVED",
        "summary": "gcp-sandbox-legacy formally closed and removed from active hygiene scope.",
    },
    "C4": {
        "tag": "IAM_HYGIENE_MANDATE",
        "mandate_id": "IAM-MND-C4-782",
        "cycle": "C4",
        "ou_id": "OU-02",
        "action": "PRIVILEGE_CREEP",
        "delta_priv": 3,
        "summary": "Cross-account warehouse role expansion increased priv_factor by +3.",
    },
}

ARCHIVE_SEAL = "IAM-HYG-M04-06"
