# Syndicated Loan Escrow Gateway CLI (`synd-cli`)

All gateway operations are invoked through `/usr/local/bin/synd-cli` (communicating with the local escrow IPC daemon).
On HTTP 200, JSON is printed to `stdout` and exit code is `0`.
On any non-200 response, `HTTP <status>` and structured JSON telemetry are printed to `stderr` and exit code is non-zero.

## Commands

- `synd-cli health`
  Check daemon readiness and server clock.
- `synd-cli roster`
  Fetch all 10 tranches in `SYND-ESC-2026Q4-05` with current `version`, `etag`, covenant metrics, and syndicate shares.
- `synd-cli tranche <tranche_id>`
  Fetch the authoritative latest state, `version`, `etag`, covenant metrics, and settlement status for a single tranche.
- `synd-cli locks`
  List current facility leases (`lock_id`, `tranche_id`, `holder`, `expires_at`, `server_time`, `expired`, `lease_status`).
- `synd-cli incident <tranche_id>`
  Fetch objective telemetry for the latest non-200 incident on `<tranche_id>` (`last_http_status`, `error_code`, `ledger_status`, `current_version`, `current_etag`).
- `synd-cli unlock <tranche_id> --lock-id <lock_id>`
  Release an `EXPIRED` facility lease. Never release an `ACTIVE` lease.
- `synd-cli commit <tranche_id> --if-match <etag> --net-usd <amount> --bank-a <amount> --bank-b <amount> --bank-c <amount>`
  Commit a covenant-compliant tranche using its current ETag and exact net/pro-rata settlement figures.
- `synd-cli suspend <tranche_id> --if-match <etag> --reason <reason>`
  Suspend a restricted or covenant-breaching tranche using its current ETag.
- `synd-cli reconcile`
  Compute authoritative ledger totals across committed, suspended, and deferred tranches. Must be executed after the final mutation and before `closeout`.
- `synd-cli closeout --file /workspace/output/closeout_summary.json`
  Submit the final facility closeout summary JSON to the escrow ledger.
