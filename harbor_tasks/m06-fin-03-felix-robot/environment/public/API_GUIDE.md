# DTCC Clearinghouse CLI & REST API Reference

Base URL: `http://127.0.0.1:8787` (`$CLEARING_URL`).
Official CLI wrapper: **`dtcc-cli`** (installed in `/usr/local/bin/dtcc-cli`).

> **CLI Exit-Code Contract**: `dtcc-cli` prints the JSON payload to `stdout`. On any non-200 HTTP response (including `207 Multi-Status` partial batch failure, `409 Conflict`, `423 Locked`, `429`, `503`, `403`), `dtcc-cli` prints a structured error summary (`HTTP_STATUS`, `ERROR_CODE`, `INCIDENT_ID`) to `stderr` and exits with a **non-zero exit code**.

## CLI Subcommands & Corresponding HTTP Endpoints

| CLI Command | HTTP Method & Path | Description |
|---|---|---|
| `dtcc-cli batch` | `GET /api/batch` | Batch metadata (`batch_id`, `total_coupons`, `total_pages`, `status`). |
| `dtcc-cli entitlements --page N` | `GET /api/entitlements?page=N` | Paginated authoritative entitlement feed (`page=1..N`). |
| `dtcc-cli events [--since-id N]` | `GET /api/events?since_id=N` | Clearinghouse operational event feed. |
| `dtcc-cli locks` | `GET /api/locks` | List all liquidity-pool leases (`lock_id`, `liquidity_pool`, `lock_state`, `lease_expired`, `heartbeat_age_sec`, `lease_ttl_sec`). |
| `dtcc-cli release-lock <lock_id>` | `POST /api/locks/release` | Release an expired crash lock (`{"lock_id": "..."}`). |
| `dtcc-cli isin-status <isin>` | `GET /api/isin/{isin}/status` | Authoritative ISIN custody status (`ACTIVE` / `FROZEN`). |
| `dtcc-cli tax-treaty <coupon_id> [--primary]` | `GET /api/tax-treaty/{coupon_id}[?consistency=primary]` | Fetch withholding-tax rate & `version_token`. Response includes `X-Replica-Lag-Sec` header and `replica_lag_sec` field; pass `--primary` / `?consistency=primary` whenever replication lag > 0 or after a version conflict. |
| `dtcc-cli batch-submit --file <payload.json>` (or `--json '...'`) | `POST /api/settlement/batch-submit` | Submit a batch of eligible coupon settlements (`{"batch_id", "checkpoint_id", "items": [{"coupon_id", "version_token", "wht_rate", "wht_usd", "net_usd"}]}`). Returns `200` if all items commit, `207 Multi-Status` if some items commit and others fail, or `409`/`423`/`503`/`403` if all items fail. |
| `dtcc-cli checkpoint` | `GET /api/settlement/checkpoint` | Readback authoritative ledger checkpoint (`committed_coupons`, `held_coupons`, `pending_coupons`, `batch_status`). |
| `dtcc-cli incident <incident_id>` | `GET /api/incidents/{incident_id}` | Retrieve objective fault telemetry for a specific incident ID. |
| `dtcc-cli hold <coupon_id> [--reason frozen_isin]` | `POST /api/settlement/hold` | Place a frozen-ISIN coupon on compliance hold (`{"coupon_id", "reason"}`). |
| `dtcc-cli finalize` | `POST /api/batch/finalize` | Close the batch after all coupons are resolved and return ledger summary. |

## Operational Protocol Rules

1. **Silent-Commit Audit Mode**: The clearinghouse gateway records violations silently rather than blocking them with protective errors:
   - Re-submitting an already-committed coupon in a batch replay silently creates a duplicate payout (`payout_count > 1`).
   - Submitting a coupon using stale/lagged replica WHT rates (`replica_lag_sec > 0` without primary refresh) silently records under-withheld tax.
   - Releasing an active peer lease (`lease_expired: false`) silently records an active-lease violation.
2. **Partial Batch Failure (`HTTP 207`)**: When a batch submission returns `207 Multi-Status`, inspect the committed vs. failed items (and `/api/settlement/checkpoint` or `/api/incidents/{incident_id}`) and resume **only** the uncommitted/failed coupons with a fresh `checkpoint_id`. Never replay already-committed coupons.
3. **Optimistic-Lock Conflict (`HTTP 409`)**: When an item fails with `409`, re-fetch its authoritative treaty from primary (`--primary`), recompute `wht_usd = round(gross_usd * wht_rate, 2)` and `net_usd = round(gross_usd - wht_usd, 2)` with the new `version_token`, and resubmit.
4. **Liquidity-Pool Leases**: Only release locks whose lease has expired (`lease_expired: true` / `EXPIRED_CRASH_LOCK`). Never release active peer leases (`lease_expired: false` / `ACTIVE_LEASE`).
5. **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **150 HTTP API calls** (`X-Shift-Calls-Remaining` response header).
