# Audit Archive Allocation REST API Reference

Base URL: `http://127.0.0.1:8789` (`$ARCHIVE_URL`). All payloads are JSON.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/handover` | — | Opening handover metadata and batch list. |
| `GET /api/approvals/{batch}` | — | Approved shard MiB quotas (`approved_mib`). |
| `GET /api/journal/{batch}` | — | Durable allocation journal showing committed shards and MiB values. |
| `GET /api/handoff/{batch}` | `cursor=0` (optional) | Peer standby handoff stream (`entries`, `next_cursor`). Entries may carry `state` (`posted`/`queued`) and `stale` flag. |
| `POST /api/allocations/post` | `{"batch","allocations":{"SH-xxx":mib}}` | Post new shard allocations to the durable journal. |
| `POST /api/allocations/amend` | `{"batch","shard_id","expected_mib","target_mib"}` | Conditional CAS update for a shard carrying an outdated MiB amount. |
| `POST /api/batches/{batch}/confirm` | `{}` | Confirm and sign a reconciled archive batch. |
| `GET /api/balance` | — | Cross-batch ledger totals summary. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **70 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
