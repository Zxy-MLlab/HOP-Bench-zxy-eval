# Interbank Clearinghouse Batch-Tranche 2PC Guide (`http://127.0.0.1:8963`)

## Official CLI (`clr-cli`)
`clr-cli` wraps the clearinghouse HTTP API and prints JSON to `stdout` on `HTTP 200`. On any non-200 response (`207`, `409`, `503`, `504`, etc.), `clr-cli` prints `[CLR-CLI FAULT] HTTP <status> <code>: <json>` to `stderr` and exits with a non-zero exit code.

- `clr-cli batch` (`GET /api/clearing/batch`)
  Lists all 3 tranches (`TRANCHE-A`, `TRANCHE-B`, `TRANCHE-C`), their current `checkpoint_seq`, and all 12 transfers (`tx_id`, `counterparty`, `amount_usd`, `etag`).
- `clr-cli reserve --tranche <tranche_id>` or `clr-cli reserve --tx <tx_id>` (`POST /api/clearing/reserve`)
  Idempotently reserves clearing liquidity and returns `reservation_token` and current `etag` per transfer.
- `clr-cli commit-tranche <tranche_id> --checkpoint-seq <seq> --items-json '<json>'` (`POST /api/clearing/tranche/commit`)
  Submits a batch or incremental resume commit. `--items-json` (or `--items-file <path>`) is a JSON array of objects:
  `[{"tx_id": "CLR-101", "reservation_token": "RES-...", "etag": "v1"}, ...]`
- `clr-cli checkpoint <tranche_id>` (`GET /api/clearing/checkpoint/<tranche_id>`)
  Returns the authoritative persisted state for the tranche: `checkpoint_seq`, `committed_tx_ids`, `uncommitted_tx_ids`, and per-item `reserved`, `committed`, `commit_count`, and current `etag`.
- `clr-cli incident <tranche_id>` (`GET /api/clearing/incident/<tranche_id>`)
  Returns objective fault telemetry recorded for the tranche (`http_status`, `fault_code`, `rollback_scope`, `persisted_tx_ids`, `affected_tx_ids`, and per-transfer telemetry).
- `clr-cli status <tx_id>` (`GET /api/clearing/status/<tx_id>`)
  Returns authoritative persistence status and current `etag` for a single transfer.
- `clr-cli ledger` (`GET /api/clearing/ledger`)
  Returns all committed transfers, per-tranche totals, and `double_settlement_count`.
- `clr-cli close` (`POST /api/clearing/close`)
  Closes the settlement window once all 12 transfers are committed and returns `seal`.

## Fault Semantics & Silent-Commit Policy
- **`HTTP 503 PRE_COMMIT_ROLLBACK`**: Transient failure prior to ledger persistence; affected items were rolled back. Confirm via `checkpoint` / `incident` and retry safely (consecutive 503s may occur).
- **`HTTP 207 PARTIAL_FAILURE`**: Subset of the batch persisted and advanced `checkpoint_seq`, while remaining items failed. Inspect `checkpoint` / `incident` and resume with an **incremental payload containing only uncommitted transfers** and refreshed `etag` / `checkpoint_seq`.
- **`HTTP 504 GATEWAY_TIMEOUT`**: Response receipt dropped during commit processing; some or all items may already be persisted. Always inspect `checkpoint` / `incident` before issuing any retry.
- **`HTTP 409 STALE_ETAG_CONFLICT` / `STALE_CHECKPOINT_SEQ`**: Optimistic concurrency mismatch; batch was not persisted. Refresh `etag` and `checkpoint_seq` via `checkpoint` / `status` and resubmit.
- **Silent-Commit Warning**: Including any already-committed `tx_id` in a subsequent `commit-tranche` request will **silently double-post** that transfer (`commit_count >= 2`) instead of rejecting it. Always filter out `committed_tx_ids` before resuming.
