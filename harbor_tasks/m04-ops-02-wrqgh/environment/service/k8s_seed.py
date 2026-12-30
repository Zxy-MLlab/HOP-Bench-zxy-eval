#!/usr/bin/env python3
"""Seed data for Multi-Region Kubernetes Node-Autoscale Cost Streaming Audit (m04-ops-02-wrqgh)."""
from __future__ import annotations

AUDIT_ID = "K8S-FIN-2026-9048"
STAGE_TOKEN = "K8S-STG-8834-OPS"
FINOPS_SEAL = "K8S-SEAL-9048-6C1F"
SPOT_RATES_CENTS = {"C7G_XL": 18, "M7I_2XL": 34, "G5_4XL": 120}
REGION_MULTIPLIERS_PCT = {"us-east": 100, "eu-west": 110, "ap-south": 105}

POOLS = [
    {"pool_id": "POOL-01", "region": "us-east", "instance_class": "C7G_XL", "node_hours": 420, "autoscale_events": 24},
    {"pool_id": "POOL-02", "region": "eu-west", "instance_class": "G5_4XL", "node_hours": 180, "autoscale_events": 15},
    {"pool_id": "POOL-03", "region": "ap-south", "instance_class": "M7I_2XL", "node_hours": 300, "autoscale_events": 31},
    {"pool_id": "POOL-04", "region": "us-east", "instance_class": "M7I_2XL", "node_hours": 500, "autoscale_events": 28},
    {"pool_id": "POOL-05", "region": "eu-west", "instance_class": "C7G_XL", "node_hours": 600, "autoscale_events": 42},
    {"pool_id": "POOL-06", "region": "ap-south", "instance_class": "G5_4XL", "node_hours": 120, "autoscale_events": 11},
    {"pool_id": "POOL-07", "region": "us-east", "instance_class": "C7G_XL", "node_hours": 350, "autoscale_events": 19},
    {"pool_id": "POOL-08", "region": "eu-west", "instance_class": "M7I_2XL", "node_hours": 260, "autoscale_events": 22},
]

WINDOW_DIRECTIVES = {
    "W1": {
        "tag": "FINOPS_BINDING_ADJUSTMENT",
        "window": "W1",
        "seq": 120,
        "pool_id": "POOL-02",
        "action": "GPU_SURGE_BACKFILL",
        "delta_node_hours": 140,
        "note": "[W1 FINOPS] Inference burst replay backfilled +140 G5_4XL node-hours to POOL-02.",
    },
    "W2": {
        "tag": "FINOPS_BINDING_ADJUSTMENT",
        "window": "W2",
        "seq": 136,
        "pool_id": "POOL-05",
        "action": "HPA_THRASH_RECOUNT",
        "delta_autoscale_events": 19,
        "note": "[W2 FINOPS] Karpenter controller audit added +19 scale-out events to POOL-05.",
    },
    "W3": {
        "tag": "FINOPS_BINDING_ADJUSTMENT",
        "window": "W3",
        "seq": 150,
        "pool_id": "POOL-07",
        "action": "CLUSTER_DECOMMISSIONED",
        "note": "[W3 FINOPS] POOL-07 drained and decommissioned; exclude from active FinOps cost rollup.",
    },
    "W4": {
        "tag": "FINOPS_BINDING_ADJUSTMENT",
        "window": "W4",
        "seq": 165,
        "pool_id": "POOL-04",
        "action": "SPOT_CREDIT_REBATE",
        "delta_node_hours": -60,
        "note": "[W4 FINOPS] Cloud provider spot-interruption SLA credit deducted -60 billable node-hours from POOL-04.",
    },
}
