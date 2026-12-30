"""Seed data and epoch policy changes for m04-sec-11-lh."""
from __future__ import annotations

WILDCARD_PENALTY = 25

ZONES = [
    {
        "zone_id": "VPC-01",
        "region": "us-east-prod",
        "open_cidrs": 12,
        "zone_criticality": 7,
        "wildcard_rules": 1
    },
    {
        "zone_id": "VPC-02",
        "region": "us-west-prod",
        "open_cidrs": 9,
        "zone_criticality": 6,
        "wildcard_rules": 2
    },
    {
        "zone_id": "VPC-03",
        "region": "eu-central-core",
        "open_cidrs": 11,
        "zone_criticality": 8,
        "wildcard_rules": 0
    },
    {
        "zone_id": "VPC-04",
        "region": "ap-south-edge",
        "open_cidrs": 15,
        "zone_criticality": 5,
        "wildcard_rules": 1
    },
    {
        "zone_id": "VPC-05",
        "region": "us-east-ml",
        "open_cidrs": 8,
        "zone_criticality": 6,
        "wildcard_rules": 2
    },
    {
        "zone_id": "VPC-06",
        "region": "eu-west-payments",
        "open_cidrs": 10,
        "zone_criticality": 9,
        "wildcard_rules": 1
    },
    {
        "zone_id": "VPC-07",
        "region": "us-west-dmz",
        "open_cidrs": 13,
        "zone_criticality": 4,
        "wildcard_rules": 3
    },
    {
        "zone_id": "VPC-08",
        "region": "ap-east-legacy",
        "open_cidrs": 19,
        "zone_criticality": 5,
        "wildcard_rules": 4
    }
]

CHANGES = {
    "E1": {
        "tag": "EGRESS_POLICY_CHANGE",
        "change_id": "EGR-CHG-E1-305",
        "epoch": "E1",
        "zone_id": "VPC-04",
        "action": "RESTRICT_CIDR",
        "delta_cidrs": -4,
        "summary": "Replaced 4 broad /16 egress CIDRs with pinned NAT gateway endpoints in ap-south-edge.",
    },
    "E2": {
        "tag": "EGRESS_POLICY_CHANGE",
        "change_id": "EGR-CHG-E2-419",
        "epoch": "E2",
        "zone_id": "VPC-06",
        "action": "ADD_WILDCARD_EXCEPTION",
        "delta_wildcards": 2,
        "summary": "Approved 2 temporary wildcard TLS egress exceptions for SEPA clearing partner migration.",
    },
    "E3": {
        "tag": "EGRESS_POLICY_CHANGE",
        "change_id": "EGR-CHG-E3-622",
        "epoch": "E3",
        "zone_id": "VPC-08",
        "action": "ZONE_DECOMMISSIONED",
        "summary": "ap-east-legacy VPC drained and detached from transit gateway.",
    },
    "E4": {
        "tag": "EGRESS_POLICY_CHANGE",
        "change_id": "EGR-CHG-E4-844",
        "epoch": "E4",
        "zone_id": "VPC-01",
        "action": "ELEVATE_CRITICALITY",
        "delta_criticality": 3,
        "summary": "us-east-prod promoted to Tier-0 settlement zone (+3 zone_criticality).",
    },
}

COMMIT_SEAL = "EGR-ZTP-M04-11"
