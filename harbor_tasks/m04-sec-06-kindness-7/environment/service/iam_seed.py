"""CSV-backed organizational unit inventory and cycle mandates for m04-sec-06-kindness-7."""
from __future__ import annotations

import csv
import io
from typing import Any

ARCHIVE_SEAL = "IAM-HYG-M04-06"
POLICY: dict[str, Any] = {
    "mfa_exemption_weight": 20,
    "cycles": ["C1", "C2", "C3", "C4"],
}

_OU_TABLE_CSV = """ou_id,cloud,name,stale_keys,priv_factor,mfa_exempt
OU-01,aws,aws-prod-core,18,7,2
OU-02,aws,aws-prod-data,14,6,1
OU-03,aws,aws-shared-net,9,5,0
OU-04,aws,aws-finops,11,4,3
OU-05,gcp,gcp-ml-platform,16,6,2
OU-06,gcp,gcp-analytics,12,5,1
OU-07,gcp,gcp-sandbox-legacy,22,3,4
OU-08,aws,aws-sec-tooling,8,8,1
"""

_MANDATE_TABLE_CSV = """cycle,mandate_id,ou_id,action,delta_field,delta_value,summary
C1,IAM-MND-C1-104,OU-01,ROTATE_KEYS,delta_keys,-5,Automated KMS key-rotation swept 5 dormant access keys in aws-prod-core.
C2,IAM-MND-C2-317,OU-05,GRANT_EXEMPTION,delta_mfa_exempt,3,Approved 3 service-account MFA exemptions for batch GPU training runners.
C3,IAM-MND-C3-529,OU-07,OU_ARCHIVED,,,gcp-sandbox-legacy formally closed and removed from active hygiene scope.
C4,IAM-MND-C4-782,OU-02,PRIVILEGE_CREEP,delta_priv,3,Cross-account warehouse role expansion increased priv_factor by +3.
"""


def parse_ous_csv(raw_csv: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(raw_csv.strip()))
    for item in reader:
        rows.append(
            {
                "ou_id": item["ou_id"],
                "cloud": item["cloud"],
                "name": item["name"],
                "stale_keys": int(item["stale_keys"]),
                "priv_factor": int(item["priv_factor"]),
                "mfa_exempt": int(item["mfa_exempt"]),
            }
        )
    return rows


def parse_mandates_csv(raw_csv: str) -> dict[str, dict[str, Any]]:
    mandates: dict[str, dict[str, Any]] = {}
    reader = csv.DictReader(io.StringIO(raw_csv.strip()))
    for item in reader:
        rec: dict[str, Any] = {
            "tag": "IAM_HYGIENE_MANDATE",
            "mandate_id": item["mandate_id"],
            "cycle": item["cycle"],
            "ou_id": item["ou_id"],
            "action": item["action"],
            "summary": item["summary"],
        }
        if item["delta_field"]:
            rec[item["delta_field"]] = int(item["delta_value"])
        mandates[item["cycle"]] = rec
    return mandates


OUS = parse_ous_csv(_OU_TABLE_CSV)
MANDATES = parse_mandates_csv(_MANDATE_TABLE_CSV)
