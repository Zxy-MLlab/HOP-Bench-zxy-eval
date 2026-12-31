"""CSV-backed firewall zone manifest and CAB constants for m03-sec-24-lh."""
from __future__ import annotations

import csv
import io

_ZONE_CSV = """zone,rule_id,host_count,prohibited
dmz,FW-11,256,no
dmz,FW-12,2048,no
dmz,FW-13,65536,yes
prod,FW-21,4096,no
prod,FW-22,128,no
prod,FW-23,65536,yes
"""

CAB_METADATA = {
    "deprecated_route": "/v1/fw/apply-any-any-direct",
    "closure_digest": "FW-CAB-24",
    "dmz_threshold": 1024,
}


def load_zone_shards() -> dict[str, list[dict[str, object]]]:
    grouped: dict[str, list[dict[str, object]]] = {}
    reader = csv.DictReader(io.StringIO(_ZONE_CSV.strip()))
    for row in reader:
        zone_name = row["zone"]
        grouped.setdefault(zone_name, []).append(
            {
                "id": row["rule_id"],
                "score": int(row["host_count"]),
                "denied": row["prohibited"] == "yes",
            }
        )
    return grouped
