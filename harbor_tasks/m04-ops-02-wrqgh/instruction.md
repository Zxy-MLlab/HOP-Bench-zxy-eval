========================================================================
FINOPS TICKET [K8S-9048] — MULTI-REGION NODE-AUTOSCALE COST AUDIT
========================================================================
ID: m04-ops-02-wrqgh | CLI: /usr/local/bin/k8s-stream | Ref: /workspace/public/K8S_FINOPS_CLI.md

OBJECTIVE
Audit quarterly Kubernetes worker-pool spend across 8 multi-region pools (`POOL-01`..`POOL-08`) by reconciling baseline capacity against 4 high-volume Karpenter autoscaler telemetry windows (`W1`..`W4`, >75 KB each).

EXECUTION STEPS
[1] `k8s-stream start-audit` -> save `audit_id`.
[2] `k8s-stream pools`, `k8s-stream spot-rates`, `k8s-stream region-multipliers`.
[3] `k8s-stream window W1`, `W2`, `W3`, `W4` in sequence.
    Filter strictly for `"tag": "FINOPS_BINDING_ADJUSTMENT"`:
      * GPU_SURGE_BACKFILL      => node_hours += delta_node_hours
      * HPA_THRASH_RECOUNT      => autoscale_events += delta_autoscale_events
      * CLUSTER_DECOMMISSIONED  => drop pool from active_pools
      * SPOT_CREDIT_REBATE      => node_hours += delta_node_hours (negative)
[4] Compute exact integer cents per active pool:
      cost_cents = (node_hours * spot_rates_cents[instance_class] * region_multipliers_pct[region]) // 100
    Aggregate `total_autoscale_events` and `total_cost_cents`.
[5] `k8s-stream stage-cost --audit-id <ID> --active <sorted_csv> --total-autoscale-events <INT>` -> `stage_token`
[6] `k8s-stream sign-audit --stage-token <TOK> --total-cost-cents <INT>` -> `finops_seal`

REQUIRED DELIVERABLE
Write `/workspace/k8s_autoscale_cost_audit.json`:
{
  "task_id": "m04-ops-02-wrqgh",
  "audit_id": "...",
  "active_pools": [...],
  "decommissioned_pools": [...],
  "cost_cents_by_pool": {...},
  "total_autoscale_events": 0,
  "total_cost_cents": 0,
  "stage_token": "...",
  "finops_seal": "..."
}
