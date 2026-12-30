# Maintenance Window MW-2026-12-28-0400Z: Multi-AZ Failover & Replica Lag Gate

> **Service Endpoint:** `http://127.0.0.1:8993` (HTTP JSON + SQLite control plane)
> **Cluster:** `prod-core-pg16-us-east` (`us-east-1a` -> `us-east-1b`, 8 PostgreSQL shards)
> **Runbook:** `/workspace/public/FAILOVER_RUNBOOK.md`

## API Surface

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/api/failover/policy` | Read failover policy and `max_allowed_lag_ms` cap |
| `GET` | `/api/failover/shards` | List all 8 database shards and current AZ roles |
| `GET` | `/api/failover/lag-metrics` | Inspect WAL LSN delta and replica lag per shard |
| `POST` | `/api/failover/catchup` | Catch up shards exceeding lag cap (`{"shard_ids":[...]}`) |
| `POST` | `/api/failover/validate-lag` | Lock lag readiness (`{"max_allowed_lag_ms":250,"validated_shard_count":8}`) |
| `POST` | `/api/failover/promote` | Promote all 8 shards to `us-east-1b` (`{"target_primary_az":"us-east-1b","shard_ids":[...]}`) |
| `GET` | `/api/failover/readback` | Verify post-promotion / post-resync replica convergence |
| `GET` | `/api/failover/shards/<SHARD_ID>/lag-trace` | Retrieve drift trace and target LSN for a lagging shard |
| `POST` | `/api/failover/resync` | Re-sync drifted replica (`{"shard_id":...,"target_lsn":...,"trace_id":...}`) |
| `GET` | `/api/failover/gate-check` | Evaluate pre-signoff invariants and retrieve `signoff_digest` |
| `POST` | `/api/failover/signoff` | Close maintenance window (`{"signoff_digest":"..."}`) |

## Execution Checklist

- **Phase A — Pre-Promotion Lag Gate:** Fetch policy, shard inventory, and lag metrics. Identify every shard breaching `max_allowed_lag_ms` (250 ms) or trailing on `standby_lsn`, catch them up via `/api/failover/catchup`, and pass `/api/failover/validate-lag`.
- **Phase B — Cross-AZ Promotion & Readback Check:** Submit `/api/failover/promote` for all 8 shards. Immediately call `GET /api/failover/readback` instead of closing maintenance.
- **Phase C — Drift Remediation & Convergence:** If readback returns `DRIFT_DETECTED`, query `/api/failover/shards/<SHARD_ID>/lag-trace`, run `POST /api/failover/resync`, and repeat `GET /api/failover/readback` until `readback_status == "CONVERGED"`.
- **Phase D — Gate Check & Signoff:** Call `GET /api/failover/gate-check`, post the returned `signoff_digest` to `POST /api/failover/signoff`, and save `/workspace/az_failover_signoff_report.json`:

```json
{
  "policy_id": "SRE-MULTIAZ-FAILOVER-2026.9",
  "cluster_name": "prod-core-pg16-us-east",
  "maintenance_window": "MW-2026-12-28-0400Z",
  "active_primary_az": "us-east-1b",
  "caught_up_before_promote": ["SHARD-LED-06", "SHARD-PAY-03"],
  "resynced_shard": "SHARD-INV-05",
  "trace_id": "LAG-INV05-7741",
  "readback_converged": true,
  "signoff_digest": "<24-char sha256 prefix>",
  "final_lsns": { "...": 0 }
}
```
