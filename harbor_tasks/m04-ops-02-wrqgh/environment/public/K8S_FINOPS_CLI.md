# `k8s-stream` CLI Reference (m04-ops-02-wrqgh)

- `k8s-stream start-audit` -> initializes the FinOps audit and returns `audit_id`
- `k8s-stream pools` -> lists baseline metrics for `POOL-01`..`POOL-08`
- `k8s-stream spot-rates` -> returns `spot_rates_cents` by `instance_class`
- `k8s-stream region-multipliers` -> returns `region_multipliers_pct` by `region`
- `k8s-stream window <W1|W2|W3|W4>` -> streams >75 KB of autoscaler logs; filter for `tag == "FINOPS_BINDING_ADJUSTMENT"`
- `k8s-stream stage-cost --audit-id <ID> --active <csv> --total-autoscale-events <INT>` -> returns `stage_token`
- `k8s-stream sign-audit --stage-token <TOK> --total-cost-cents <INT>` -> returns `finops_seal`
