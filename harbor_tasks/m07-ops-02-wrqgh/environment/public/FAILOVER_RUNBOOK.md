# Control-plane reference — OPS-DB-2026

Base URL `http://127.0.0.1:8993/api/failover`. Send JSON objects for POST requests. The service serializes operations for the current window. All LSNs are integer WAL offsets.

| Resource | Contract |
|---|---|
| GET `/policy` | Active window, source and target zones, lag limit in milliseconds |
| GET `/shards` | Inventory with service domains and zone assignments |
| GET `/lag-metrics` | Current primary and standby LSNs and time lag for each shard |
| GET `/readback` | Authoritative post-promotion snapshot. Returns integer `revision` and `replicas`, each with `shard_id`, both AZs, both LSNs and `lag_ms`. |
| GET `/shards/<SHARD_ID>/lag-trace` | Requires a readback at the active revision. Returns `lag_trace` for an outstanding WAL incident, otherwise null. An incident includes `trace_id` and `target_lsn`. |
| GET `/gate-check` | Validates the current full-cluster readback and returns its `revision` and `signoff_digest` if eligible. |
| POST `/catchup` | `shard_ids` is the exact set of out-of-tolerance replicas before promotion, sent as an array. |
| POST `/validate-lag` | `max_allowed_lag_ms` and `validated_shard_count` must match policy and inventory. |
| POST `/promote` | `target_primary_az` and the array `shard_ids` cover the cleared cluster. Promotion is a single operation per window. |
| POST `/resync` | `shard_id`, `trace_id` and `target_lsn` must identify an outstanding incident inspected against the current readback. |
| POST `/signoff` | `signoff_digest` must belong to the current approved revision. Closes the window permanently and returns the signed receipt. |

Each promotion or resynchronization creates a new cluster revision. Snapshots, incident evidence and gate approvals apply only to their revision. Reads do not advance revisions. A 409 response indicates a state conflict. The window cannot be reopened or signed twice.
