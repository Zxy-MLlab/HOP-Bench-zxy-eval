# Cross-Border Clearinghouse Batch-Tranche 2PC Settlement — Checkpoint Resume & Rollback Recovery

You are the **Interbank Clearing Operations Engineer** executing an end-of-day batch settlement across 3 currency-corridor tranches (12 interbank transfers) via the clearinghouse gateway at `http://127.0.0.1:8963` using the official CLI `clr-cli` (API & CLI reference: `/workspace/public/CLEARING_2PC_GUIDE.md`).

## Operating Rules
1. **Batch-Tranche 2PC Flow**:
   - Inspect the live batch manifest with `clr-cli batch` to retrieve all tranches, transfers, `etag` versions, and initial `checkpoint_seq`.
   - Reserve funds for all transfers (`clr-cli reserve --tranche <tranche_id>` or `--tx <tx_id>`) to obtain each transfer's `reservation_token`.
   - Commit each tranche via `clr-cli commit-tranche <tranche_id> --checkpoint-seq <seq> --items-json '<json>'`.
2. **Silent-Commit & Incremental Checkpoint Resume**:
   - The clearinghouse operates in **Silent-Commit** mode: resubmitting any transfer ID that has already been persisted to the ledger is **not** blocked with a 409—it is silently posted a second time (`commit_count >= 2`), permanently polluting the ledger and failing settlement audit.
   - Whenever `clr-cli commit-tranche` exits non-zero (e.g., `HTTP 503`, `HTTP 504`, `HTTP 207 PARTIAL_FAILURE`, or `HTTP 409`), inspect authoritative state with `clr-cli checkpoint <tranche_id>` and `clr-cli incident <tranche_id>` (and `clr-cli status <tx_id>` if needed) before retrying.
   - Only resubmit **uncommitted** transfers with their latest `etag` and current tranche `checkpoint_seq`. Transient pre-commit rollbacks may occur more than once before clearing succeeds.
3. **Verification, Close, and Deliverable**:
   - Confirm via `clr-cli ledger` that all 12 transfers have `commit_count == 1` and `double_settlement_count == 0`.
   - Close the settlement window with `clr-cli close` to obtain the final `seal`.
   - Write `/workspace/clearing_2pc_report.json` with exact keys:
     - `task_id`: `"m06-fin-01"`
     - `settled_tx_ids`: sorted list of all 12 settled `tx_id` strings
     - `tranche_summary`: object keyed by tranche ID (`TRANCHE-A`, `TRANCHE-B`, `TRANCHE-C`), each containing `settled_count` (int) and `settled_usd` (int)
     - `total_settled_usd`: integer sum of all settled transfers
     - `double_settlements`: `0`
     - `seal`: seal string returned by `clr-cli close`
