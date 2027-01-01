# `sec-chg` CLI Reference

`sec-chg` communicates with the local security change coordinator daemon (`http://127.0.0.1:9027`), which persists all drafts, rollbacks, commits, and seals into a local Git audit repository.

On any non-200 HTTP response, `sec-chg` writes `HTTP <status>` and a structured JSON payload to `stderr` and exits with a non-zero exit code.

## Commands
- `sec-chg list-changes` — Lists all 8 security change items (`change_id`, `node_id`, `bastion_host`, `key_state`, `draft_state`, `committed`).
- `sec-chg breakglass-guard` — Lists protected `ACTIVE_BREAKGLASS` items that must never be modified.
- `sec-chg node-status` — Returns raw execution node telemetry (`node_id`, `state`, `last_error_code`, `corrupt_drafts`, `heal_count`).
- `sec-chg list-locks` — Lists current execution locks (`lock_id`, `target_id`, `node_id`, `status`, `lease_expired`, `ttl_remaining_sec`, `heartbeat_alive`).
- `sec-chg release-lock <lock_id>` — Releases a lock. Only release locks whose `lease_expired` is `true`; never release an `ACTIVE` lock.
- `sec-chg heal-node <node_id>` — Recovers a `CRASHED` or `DEGRADED` execution node back to `HEALTHY`.
- `sec-chg stage <change_id>` — Phase 1: writes a clean change draft to the Git audit repository.
- `sec-chg rollback-draft <change_id>` — Reverts a `CORRUPTED` draft in the Git audit repository before re-staging.
- `sec-chg commit <change_id>` — Phase 2: commits a cleanly staged change to the Git audit repository and assigns `change_serial`.
- `sec-chg incident <change_id>` — Returns objective telemetry for a change (`node_state`, `draft_integrity`, `git_commit_present`, `git_commit_sha`, `last_http_status`, `last_error_code`).
- `sec-chg git-ledger` — Reads the authoritative committed change ledger from the Git audit repository.
- `sec-chg seal-change` — Tags and seals `CRQ-9027` in the Git audit repository once all eligible changes are committed, all nodes are `HEALTHY`, and the Git ledger is reconciled.
