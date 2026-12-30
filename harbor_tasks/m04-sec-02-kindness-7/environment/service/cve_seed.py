"""Cloud vulnerability asset seed and 4-batch CVE rulings (m04-sec-02-kindness-7)."""

SERVICES = [
    {"service_id": "SVC-01", "region": "us-east",    "hosts": 20, "weight": 9},
    {"service_id": "SVC-02", "region": "eu-west",    "hosts": 15, "weight": 8},
    {"service_id": "SVC-03", "region": "ap-south",   "hosts": 25, "weight": 6},
    {"service_id": "SVC-04", "region": "us-west",    "hosts": 10, "weight": 10},
    {"service_id": "SVC-05", "region": "eu-central", "hosts": 18, "weight": 7},
    {"service_id": "SVC-06", "region": "ap-east",    "hosts": 30, "weight": 5},
    {"service_id": "SVC-07", "region": "us-east",    "hosts": 12, "weight": 9},
    {"service_id": "SVC-08", "region": "sa-east",    "hosts": 14, "weight": 6},
]

ADVISORIES = {
    "B1": {"tag": "MANDATORY_ADVISORY", "service_id": "SVC-01", "action": "PATCH_REDUCE",     "delta_weight": -3, "detail": "Emergency hotfix lowered SVC-01 CVSS weight by 3."},
    "B2": {"tag": "MANDATORY_ADVISORY", "service_id": "SVC-04", "action": "SCALE_EXPOSURE",   "delta_hosts": 5,   "detail": "Replica failover added 5 exposed hosts to SVC-04."},
    "B3": {"tag": "MANDATORY_ADVISORY", "service_id": "SVC-06", "action": "DECOMMISSIONED",                       "detail": "Legacy ap-east CDN SVC-06 retired; exclude from open SLA risk."},
    "B4": {"tag": "MANDATORY_ADVISORY", "service_id": "SVC-02", "action": "SEVERITY_UPGRADE", "delta_weight": 2,  "detail": "Zero-day exploit chain raised SVC-02 CVSS weight by 2."},
}

SEAL = "CVE-SLA-M04-02"
