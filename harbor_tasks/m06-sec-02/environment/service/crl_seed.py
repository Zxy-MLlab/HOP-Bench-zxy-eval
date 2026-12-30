"""Zero-trust X.509 certificate inventory and dual-mode fault spec (m06-sec-02)."""

CERTS = [
    {"cert_id": "CERT-101", "cn": "edge-tls-01",      "status": "COMPROMISED", "tier": 1},
    {"cert_id": "CERT-102", "cn": "auth-mtls-02",     "status": "VALID",       "tier": 1},
    {"cert_id": "CERT-103", "cn": "vpn-gw-03",        "status": "COMPROMISED", "tier": 2},
    {"cert_id": "CERT-104", "cn": "k8s-apiserver-04", "status": "COMPROMISED", "tier": 1},
    {"cert_id": "CERT-105", "cn": "billing-sign-05",  "status": "COMPROMISED", "tier": 1},
    {"cert_id": "CERT-106", "cn": "cdn-leaf-06",      "status": "VALID",       "tier": 3},
    {"cert_id": "CERT-107", "cn": "db-repl-07",       "status": "COMPROMISED", "tier": 2},
    {"cert_id": "CERT-108", "cn": "ci-runner-08",     "status": "COMPROMISED", "tier": 3},
]

HSM_503_CERT = "CERT-103"
DROP_504_CERT = "CERT-105"
SEAL = "CRL-ZT-M06-02"
