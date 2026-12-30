# Maintenance window MW-2026-12-28-0400Z — Cross-AZ database failover

Transfer the eight PostgreSQL shards of `prod-core-pg16-us-east` to the standby zone under the current maintenance policy. Use the local control plane at `http://127.0.0.1:8993`. The API reference is in `/workspace/public/FAILOVER_RUNBOOK.md`.

Before promotion, reconcile the policy, inventory and lag metrics. Catch up only replicas outside tolerance and obtain clearance for the whole cluster. A replica is in tolerance only when the two LSNs agree and its lag is at or below the policy cap.

A successful write acknowledges that operation alone. WAL traffic during the window may change other shards. Sign off the window once, only on evidence from an authoritative readback of **all eight shards at the current revision**. Every primary must be in the target zone, every standby in the source zone and every replica in tolerance. Preserve the trace of each correction. A rejected request has no effect on the cluster.

Save the signed handover as `/workspace/az_failover_signoff_report.json` with exactly these fields.

| Field | Value |
|---|---|
| `policy_id`, `cluster_name`, `maintenance_window` | Identifiers from the active policy |
| `active_primary_az` | Verified primary zone |
| `caught_up_before_promote` | Array of distinct shard IDs caught up before promotion, in any order |
| `resync_traces` | Object mapping each shard resynchronized after promotion to its trace ID, empty if none |
| `verified_revision` | Integer revision of the accepted readback |
| `readback_converged` | Boolean indicating whether the full cluster passed the checks |
| `final_lsns` | Object mapping every shard ID to its integer primary LSN at that revision |
| `signoff_digest` | Digest on the signed receipt |

The handover and signed control-plane state determine binary task accuracy. Accuracy, workflow coverage, dependency order and useful-call fraction have equal weight. Each required milestone earns useful-call credit once, including distinct revision readbacks. Rejected requests and redundant calls count toward the call total.
