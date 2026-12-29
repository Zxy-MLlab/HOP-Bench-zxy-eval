"""Seed data and epoch rule amendments for m04-sec-20-fyzev."""
from __future__ import annotations

ANY_ANY_PENALTY = 28

FIREWALLS = [
    {"firewall_id": "FW-01", "region": "na-east-perimeter", "shadow_rules": 11, "zone_weight": 6, "any_any_hits": 1},
    {"firewall_id": "FW-02", "region": "na-west-perimeter", "shadow_rules": 8, "zone_weight": 7, "any_any_hits": 2},
    {"firewall_id": "FW-03", "region": "eu-central-hub", "shadow_rules": 14, "zone_weight": 5, "any_any_hits": 1},
    {"firewall_id": "FW-04", "region": "eu-north-edge", "shadow_rules": 7, "zone_weight": 8, "any_any_hits": 0},
    {"firewall_id": "FW-05", "region": "ap-northeast-core", "shadow_rules": 10, "zone_weight": 7, "any_any_hits": 3},
    {"firewall_id": "FW-06", "region": "ap-southeast-transit", "shadow_rules": 13, "zone_weight": 4, "any_any_hits": 2},
    {"firewall_id": "FW-07", "region": "me-central-dmz", "shadow_rules": 9, "zone_weight": 6, "any_any_hits": 1},
    {"firewall_id": "FW-08", "region": "sa-east-legacy", "shadow_rules": 16, "zone_weight": 5, "any_any_hits": 4},
]

AMENDMENTS = {
    "E1": {
        "tag": "FIREWALL_RULE_AMENDMENT",
        "amendment_id": "FW-E1-193",
        "epoch": "E1",
        "firewall_id": "FW-03",
        "action": "PRUNE_SHADOW_RULES",
        "delta_shadow": -5,
        "summary": "Removed 5 redundant shadowed ACL entries on eu-central-hub after rule-graph compaction.",
    },
    "E2": {
        "tag": "FIREWALL_RULE_AMENDMENT",
        "amendment_id": "FW-E2-347",
        "epoch": "E2",
        "firewall_id": "FW-04",
        "action": "FLAG_ANY_ANY_HIT",
        "delta_any_any": 2,
        "summary": "Detected 2 permissive ANY/ANY fallback matches on eu-north-edge during BGP failover.",
    },
    "E3": {
        "tag": "FIREWALL_RULE_AMENDMENT",
        "amendment_id": "FW-E3-582",
        "epoch": "E3",
        "firewall_id": "FW-08",
        "action": "DECOMMISSION_FIREWALL",
        "summary": "sa-east-legacy firewall pair drained and retired from global transit backbone.",
    },
    "E4": {
        "tag": "FIREWALL_RULE_AMENDMENT",
        "amendment_id": "FW-E4-764",
        "epoch": "E4",
        "firewall_id": "FW-01",
        "action": "PROMOTE_ZONE_WEIGHT",
        "delta_weight": 3,
        "summary": "na-east-perimeter promoted to Tier-0 core ingress (+3 zone_weight).",
    },
}

LEDGER_SEAL = "FW-SHD-M04-20"
