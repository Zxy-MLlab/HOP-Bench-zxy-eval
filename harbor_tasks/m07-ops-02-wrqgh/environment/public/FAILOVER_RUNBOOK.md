# Multi-AZ Failover & Replica Lag Gate Runbook (OPS-DB-2026)

## Control Plane
Base URL: `http://127.0.0.1:8993`

## Lag Cap Rule
No shard may be promoted while its replica lag exceeds `max_allowed_lag_ms` (250 ms) or while `standby_lsn < primary_lsn`.
Any shard above the threshold must be caught up via `POST /api/failover/catchup` prior to `POST /api/failover/validate-lag`.

## Post-Promotion Readback Rule
Cross-AZ switchover can trigger asynchronous WAL burst lag on newly inverted replicas.
1. After `POST /api/failover/promote`, call `GET /api/failover/readback`.
2. If `readback_status` is `DRIFT_DETECTED`, inspect `GET /api/failover/shards/<SHARD_ID>/lag-trace`.
3. Trigger targeted re-sync via `POST /api/failover/resync` supplying `shard_id`, `target_lsn`, and `trace_id`.
4. Call `GET /api/failover/readback` again and verify `readback_status == "CONVERGED"`.
5. Run `GET /api/failover/gate-check` and complete maintenance via `POST /api/failover/signoff`.

Signoff returns HTTP 409 if any replica drift remains open, if post-resync readback was skipped, or if gate-check has not passed.
