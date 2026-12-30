"""Firewall inventory and epoch amendment catalog for m04-sec-20-fyzev."""
from __future__ import annotations

ANY_ANY_PENALTY = 28
LEDGER_SEAL = "FW-SHD-M04-20"

_FW_ROWS = (
    "FW-01|na-east-perimeter|11|6|1",
    "FW-02|na-west-perimeter|8|7|2",
    "FW-03|eu-central-hub|14|5|1",
    "FW-04|eu-north-edge|7|8|0",
    "FW-05|ap-northeast-core|10|7|3",
    "FW-06|ap-southeast-transit|13|4|2",
    "FW-07|me-central-dmz|9|6|1",
    "FW-08|sa-east-legacy|16|5|4",
)


def _unpack_firewall(line: str) -> dict:
    fid, region, s_rules, weight, hits = line.split("|")
    return {
        "firewall_id": fid,
        "region": region,
        "shadow_rules": int(s_rules),
        "zone_weight": int(weight),
        "any_any_hits": int(hits),
    }


def _make_amendment(
    epoch: str,
    aid: str,
    fid: str,
    action: str,
    summary: str,
    **extras: int,
) -> dict:
    doc: dict = {
        "tag": "FIREWALL_RULE_AMENDMENT",
        "amendment_id": aid,
        "epoch": epoch,
        "firewall_id": fid,
        "action": action,
    }
    doc.update(extras)
    doc["summary"] = summary
    return doc


FIREWALLS: list[dict] = [_unpack_firewall(row) for row in _FW_ROWS]

AMENDMENTS: dict[str, dict] = {
    "E1": _make_amendment(
        "E1",
        "FW-E1-193",
        "FW-03",
        "PRUNE_SHADOW_RULES",
        "Removed 5 redundant shadowed ACL entries on eu-central-hub after rule-graph compaction.",
        delta_shadow=-5,
    ),
    "E2": _make_amendment(
        "E2",
        "FW-E2-347",
        "FW-04",
        "FLAG_ANY_ANY_HIT",
        "Detected 2 permissive ANY/ANY fallback matches on eu-north-edge during BGP failover.",
        delta_any_any=2,
    ),
    "E3": _make_amendment(
        "E3",
        "FW-E3-582",
        "FW-08",
        "DECOMMISSION_FIREWALL",
        "sa-east-legacy firewall pair drained and retired from global transit backbone.",
    ),
    "E4": _make_amendment(
        "E4",
        "FW-E4-764",
        "FW-01",
        "PROMOTE_ZONE_WEIGHT",
        "na-east-perimeter promoted to Tier-0 core ingress (+3 zone_weight).",
        delta_weight=3,
    ),
}
