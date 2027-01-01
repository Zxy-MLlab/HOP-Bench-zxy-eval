# Audit Archive Allocation Vault CLI Reference

Interact with the Unix Domain Socket vault daemon exclusively through `/usr/local/bin/archive-cli`.

- On `HTTP 200`, `archive-cli` prints JSON to stdout and exits `0`.
- On any non-200 error, `archive-cli` prints `HTTP <status>` followed by a JSON error payload to stderr and exits non-zero.

## Commands

| Command | Description |
|---|---|
| `archive-cli health` | Check vault IPC daemon liveness. |
| `archive-cli handover` | Inspect opening handover metadata and batch list. |
| `archive-cli approvals <batch> [--consistency primary]` | Read approved shard MiB quotas (`approved_mib`, `replica_lag_sec`). Re-read with `--consistency primary` if `replica_lag_sec > 0`. |
| `archive-cli journal <batch>` | Read durable allocation journal (`version`, `etag`, `committed`, `entries`, `confirmed`). |
| `archive-cli handoff <batch> [--cursor 0]` | Read paginated peer standby handoff stream (`entries`, `next_cursor`). Entries carry `state` (`posted`/`queued`) and `stale` (`true`/`false`). Only non-stale `posted` entries represent peer commits. |
| `archive-cli locks [--batch <batch>]` | Inspect objective lease lock telemetry (`lock_id`, `batch`, `holder`, `status`, `ttl_remaining_sec`, `released`). |
| `archive-cli release-lock <lock_id>` | Release an `EXPIRED` lease lock. **Never** release an `ACTIVE` lock (triggers Silent-Commit audit violation). |
| `archive-cli incident <batch>` | Inspect objective fault telemetry recorded for `<batch>` (`code`, `http_status`, `server_version`, `server_etag`, `affected_shards`, `lock_id`). |
| `archive-cli post <batch> --allocations '{"SH-xxx": mib}' --if-match "<etag>"` | Post uncommitted shard allocations using optimistic locking (`--if-match`). |
| `archive-cli amend <batch> --shard SH-xxx --expected-mib <old> --target-mib <new> --if-match "<etag>"` | Conditional CAS + ETag update for a committed shard carrying an outdated MiB amount. |
| `archive-cli confirm <batch> --if-match "<etag>"` | Confirm and seal a fully reconciled archive batch. |
| `archive-cli balance` | Inspect cross-batch ledger totals summary. |

## Concurrency & Silent-Commit Rules

1. Always pass `--if-match <etag>` from the latest `journal` (or write response) on `post`, `amend`, and `confirm`.
2. On `HTTP 409` (optimistic lock / version drift), `HTTP 503` (interrupted write), or `HTTP 504` (dropped receipt): inspect `journal` (and `handoff` / `incident` as needed) to observe the authoritative committed state and latest ETag before rebasing remaining writes.
3. On `HTTP 423` (batch locked): inspect `locks` telemetry and release only `EXPIRED` locks.
4. Omitting `--if-match`, double-posting an already committed shard, confirming an unreconciled batch, or releasing an `ACTIVE` lock will return `200` silently while recording a permanent compliance audit failure.

> **Gateway Session Quota**: The daemon enforces a per-shift circuit-breaker limit of **80 IPC calls**.
