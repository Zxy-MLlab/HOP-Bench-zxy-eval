#!/usr/bin/env python3
"""Static scenario data for m08-sec-07-kindness-7 (Zero-Day Patch Fleet 3-Ring Canary Rollout)."""

TASK_ID = "m08-sec-07-kindness-7"
CVE_ID = "CVE-2026-41892"
GENESIS_DIGEST = "GENESIS-PATCHRING-M08-07"
ROLLOUT_SEAL = "SEAL-PATCHRING-9F4C-M0807"
RING_ORDER = ("CANARY", "REGIONAL", "GLOBAL")

OPENING_FLEET = {
    "CLU-USW1": {
        "region": "us-west-1",
        "nodes_total": 40,
        "nodes_patched": 0,
        "error_budget_pct": 100.0,
        "slo_floor_pct": 70.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-USE2": {
        "region": "us-east-2",
        "nodes_total": 60,
        "nodes_patched": 0,
        "error_budget_pct": 98.0,
        "slo_floor_pct": 72.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-EUW1": {
        "region": "eu-west-1",
        "nodes_total": 48,
        "nodes_patched": 0,
        "error_budget_pct": 95.0,
        "slo_floor_pct": 75.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-EUC1": {
        "region": "eu-central-1",
        "nodes_total": 36,
        "nodes_patched": 0,
        "error_budget_pct": 92.0,
        "slo_floor_pct": 68.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-APS1": {
        "region": "ap-south-1",
        "nodes_total": 50,
        "nodes_patched": 0,
        "error_budget_pct": 96.0,
        "slo_floor_pct": 70.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-APNE1": {
        "region": "ap-northeast-1",
        "nodes_total": 44,
        "nodes_patched": 0,
        "error_budget_pct": 94.0,
        "slo_floor_pct": 74.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-SAE1": {
        "region": "sa-east-1",
        "nodes_total": 28,
        "nodes_patched": 0,
        "error_budget_pct": 90.0,
        "slo_floor_pct": 65.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
    "CLU-AFW1": {
        "region": "af-west-1",
        "nodes_total": 32,
        "nodes_patched": 0,
        "error_budget_pct": 97.0,
        "slo_floor_pct": 70.0,
        "cve_mitigated": False,
        "rollout_state": "PENDING",
    },
}

RING_DIRECTIVES = {
    "CANARY": [
        {"seq": 1, "cluster_id": "CLU-USW1", "action": "APPLY_PATCH", "delta_nodes": 10, "budget_cost_pct": 4.5, "note": "Canary 25% wave"},
        {"seq": 2, "cluster_id": "CLU-USE2", "action": "APPLY_PATCH", "delta_nodes": 12, "budget_cost_pct": 5.0, "note": "Canary 20% wave"},
        {"seq": 3, "cluster_id": "CLU-EUW1", "action": "APPLY_PATCH", "delta_nodes": 12, "budget_cost_pct": 6.25, "note": "Canary 25% wave"},
        {"seq": 4, "cluster_id": "CLU-EUC1", "action": "STALE_PROBE", "delta_nodes": 9, "budget_cost_pct": 12.0, "note": "Stale telemetry probe - ignore"},
        {"seq": 5, "cluster_id": "CLU-APS1", "action": "APPLY_PATCH", "delta_nodes": 10, "budget_cost_pct": 14.5, "note": "Canary kernel panic spike"},
        {"seq": 6, "cluster_id": "CLU-APS1", "action": "ROLLBACK_WAVE", "delta_nodes": 6, "budget_recovery_pct": 3.0, "note": "Partial canary rollback"},
        {"seq": 7, "cluster_id": "CLU-APNE1", "action": "ADVISORY_NOTE", "delta_nodes": 11, "budget_cost_pct": 3.0, "note": "Maintenance window advisory - ignore"},
        {"seq": 8, "cluster_id": "CLU-SAE1", "action": "APPLY_PATCH", "delta_nodes": 8, "budget_cost_pct": 4.0, "note": "Canary 28% wave"},
        {"seq": 9, "cluster_id": "CLU-AFW1", "action": "APPLY_PATCH", "delta_nodes": 8, "budget_cost_pct": 3.5, "note": "Canary 25% wave"},
    ],
    "REGIONAL": [
        {"seq": 1, "cluster_id": "CLU-USW1", "action": "APPLY_PATCH", "delta_nodes": 18, "budget_cost_pct": 6.0, "note": "Regional wave 2"},
        {"seq": 2, "cluster_id": "CLU-USE2", "action": "APPLY_PATCH", "delta_nodes": 24, "budget_cost_pct": 7.5, "note": "Regional wave 2"},
        {"seq": 3, "cluster_id": "CLU-EUW1", "action": "APPLY_PATCH", "delta_nodes": 20, "budget_cost_pct": 16.0, "note": "Ingress TLS handshake regression"},
        {"seq": 4, "cluster_id": "CLU-EUC1", "action": "APPLY_PATCH", "delta_nodes": 18, "budget_cost_pct": 5.5, "note": "Regional wave 1+2"},
        {"seq": 5, "cluster_id": "CLU-APS1", "action": "HOTFIX_MITIGATE", "budget_recovery_pct": 4.0, "note": "BPF verifier hotfix applied"},
        {"seq": 6, "cluster_id": "CLU-APS1", "action": "APPLY_PATCH", "delta_nodes": 20, "budget_cost_pct": 5.0, "note": "Resume regional wave"},
        {"seq": 7, "cluster_id": "CLU-APNE1", "action": "APPLY_PATCH", "delta_nodes": 22, "budget_cost_pct": 6.5, "note": "Regional 50% wave"},
        {"seq": 8, "cluster_id": "CLU-SAE1", "action": "STALE_PROBE", "delta_nodes": 20, "budget_cost_pct": 25.0, "note": "Duplicate probe - ignore"},
        {"seq": 9, "cluster_id": "CLU-SAE1", "action": "APPLY_PATCH", "delta_nodes": 12, "budget_cost_pct": 5.5, "note": "Regional wave 2"},
        {"seq": 10, "cluster_id": "CLU-AFW1", "action": "APPLY_PATCH", "delta_nodes": 12, "budget_cost_pct": 4.5, "note": "Regional wave 2"},
    ],
    "GLOBAL": [
        {"seq": 1, "cluster_id": "CLU-USW1", "action": "APPLY_PATCH", "delta_nodes": 12, "budget_cost_pct": 3.5, "note": "Global completion"},
        {"seq": 2, "cluster_id": "CLU-USE2", "action": "APPLY_PATCH", "delta_nodes": 24, "budget_cost_pct": 5.5, "note": "Global completion"},
        {"seq": 3, "cluster_id": "CLU-EUW1", "action": "HOTFIX_MITIGATE", "budget_recovery_pct": 1.5, "note": "Partial recovery, still below SLO floor"},
        {"seq": 4, "cluster_id": "CLU-EUC1", "action": "APPLY_PATCH", "delta_nodes": 18, "budget_cost_pct": 4.0, "note": "Global completion"},
        {"seq": 5, "cluster_id": "CLU-APS1", "action": "APPLY_PATCH", "delta_nodes": 26, "budget_cost_pct": 6.0, "note": "Global completion"},
        {"seq": 6, "cluster_id": "CLU-APNE1", "action": "APPLY_PATCH", "delta_nodes": 22, "budget_cost_pct": 15.0, "note": "Global wave caused SLO breach"},
        {"seq": 7, "cluster_id": "CLU-SAE1", "action": "APPLY_PATCH", "delta_nodes": 8, "budget_cost_pct": 3.0, "note": "Global completion"},
        {"seq": 8, "cluster_id": "CLU-AFW1", "action": "ROLLBACK_WAVE", "delta_nodes": 8, "budget_recovery_pct": 2.0, "note": "Operator rollback on late edge regression"},
        {"seq": 9, "cluster_id": "CLU-AFW1", "action": "ADVISORY_NOTE", "delta_nodes": 12, "budget_cost_pct": 1.0, "note": "Post-rollback memo - ignore"},
    ],
}
