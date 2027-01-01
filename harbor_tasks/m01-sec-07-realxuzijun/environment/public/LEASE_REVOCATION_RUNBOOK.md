# Lease Revocation Controller Reference (`http://127.0.0.1:9013` / `lease-ctl`)

## Official CLI (`lease-ctl`)
On `HTTP 200`, `lease-ctl` prints JSON to `stdout` and exits `0`.
On any non-200 status, `lease-ctl` prints structured JSON `{"ok": false, "http_status": ..., "endpoint": ..., "body": ...}` to `stderr` and exits non-zero (`2` = HTTP 425 stage gate hold, `3` = HTTP 503 transient busy, `4` = HTTP 410 archived/no-replay, `5` = HTTP 429 budget exceeded, `1` = other error).

| CLI Command | HTTP Equivalent | Purpose |
| --- | --- | --- |
| `lease-ctl health` | `GET /health` | Liveness check (excluded from call budget). |
| `lease-ctl policy` | `GET /api/lease/policy` | Returns `plan_id`, `max_rounds` (5), `total_quota` (240), `call_budget` (48), `round_transfer_cap` (14), `max_cumulative_donated_per_cluster` (14), `audit_mode`, and `archive_no_replay`. |
| `lease-ctl clusters` | `GET /api/lease/clusters` | Lists all 8 clusters with `revocation_quota`, `stale_leases`, `min_reserve`, and `available_surplus`. (Under `archive_no_replay: true`, historical `cumulative_donated` is not re-served.) |
| `lease-ctl renewals` | `GET /api/lease/renewals` | Lists stale-sidecar renewal events for the active round. May return transient `HTTP 503` (`retryable: true`); retry immediately. |
| `lease-ctl directives` | `GET /api/lease/directives` | Lists active-round security directives (reserve shifts and retroactive audit checks). |
| `lease-ctl round-receipts <round>` | `GET /api/lease/round/<r>/receipts` | Returns transfer receipts for an unarchived round; returns `HTTP 410 Gone` for archived rounds under `archive_no_replay: true`. |
| `lease-ctl quarantine --renewal-id <id>` | `POST /api/lease/quarantine-sidecar` | Body: `{"renewal_id": "..."}`. Quarantines the sidecar and adds `renewed_leases` to the target cluster's `stale_leases`. |
| `lease-ctl rebalance --renewal-id <id> --donor <cid> --units <n>` | `POST /api/lease/rebalance-quota` | Body: `{"renewal_id": "...", "donor_cluster": "...", "quota_units": n}`. Transfers quota from donor to target cluster. |
| `lease-ctl retro-reconcile --directive-id <id> --ref-renewal <rid> --original-donor <cid> --original-units <n>` | `POST /api/lease/retro-reconcile` | Body: `{"directive_id": "...", "ref_renewal_id": "...", "original_donor": "...", "original_units": n}`. Reconciles a retroactive audit directive against your cross-round ledger. |
| `lease-ctl advance` | `POST /api/lease/advance` | Archives the current round and advances to the next round (or returns `HTTP 425` if the next stage gate is held, or `converged: true` after Round 5). |
| `lease-ctl status` | `GET /api/lease/convergence-status` | Returns `current_round`, `pending_rounds_remaining`, `overloaded_clusters`, `provisional_balance`, `converged`, and `ready_to_seal`. |
| `lease-ctl seal` | `POST /api/lease/seal` | Seals the converged plan and returns the canonical report including `revocation_digest`. |

## Budget, Archiving, and Silent-Commit Notes
- Call budget is **48** calls. `/health`, `HTTP 425` gate holds, and `HTTP 503` transient busy responses do **not** increment `calls_used`.
- Exceeding 48 calls returns `HTTP 429` and permanently flags a budget violation.
- In `silent_commit` audit mode, violating donor selection, cumulative donor cap (14), per-round transfer cap (14), quarantine-before-rebalance order, retroactive audit values, premature advance, or premature seal returns `HTTP 200` while recording an indelible audit defect in the WAL.
- Always wait for `converged == true` and `ready_to_seal == true` before calling `seal`.
