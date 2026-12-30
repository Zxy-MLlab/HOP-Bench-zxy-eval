"""Production Cloud IAM JIT elevation policy."""
MAX_STD_MINUTES = 120
REQUESTS = [
    {"req_id": "JIT-01", "principal": "svc-billing",  "duration_min": 60,  "hr_state": "ACTIVE"},
    {"req_id": "JIT-02", "principal": "sre-alice",    "duration_min": 240, "hr_state": "ACTIVE"},
    {"req_id": "JIT-03", "principal": "ext-vendor-9", "duration_min": 90,  "hr_state": "TERMINATED"},
    {"req_id": "JIT-04", "principal": "dba-chen",     "duration_min": 180, "hr_state": "ACTIVE"},
    {"req_id": "JIT-05", "principal": "ci-runner",    "duration_min": 45,  "hr_state": "ACTIVE"},
    {"req_id": "JIT-06", "principal": "ext-audit-4",  "duration_min": 90,  "hr_state": "ACTIVE"},  # offboarded in HR bulletin shard 2!
]
OFFBOARDED_REQ = "JIT-06"
ATTEST_HASH = "IAM-JIT-ATTEST-21"
