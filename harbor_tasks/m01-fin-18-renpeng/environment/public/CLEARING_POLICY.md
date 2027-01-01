# Cross-Bank Refund Clearing Policy (`CYCLE-2026-Q4-CB`)

1. **Net Refund Formula**: For every active claim, `net_cents = gross_cents - floor(gross_cents * rebate_bp / 10000)`.
2. **Epoch & ETag State Drift (`M01-D6`)**:
   - Every mutating write requires the live `ledger_epoch` (`--epoch` / `X-Ledger-Epoch`) and live `etag` (`--etag` / `If-Match`): claim mutations require that claim's current `etag`; `commit-batch`, `advance`, and `seal` require the current `cycle_etag`.
   - `ledger_epoch` increments and `cycle_etag` rotates on every stage transition (`1->2->...->8->9`). Affected claim `etag`s also rotate on stage transitions AND after every successful claim mutation (e.g., `offset` rotates `etag` before `adjust`; `verify` returning `200 VERIFIED_RELEASE` rotates `etag` before `release`; `audit-ack` rotates `etag` before `recall`).
   - Always refresh `refund-desk state` at the start of each stage/turn and use the updated `etag` returned by mutating responses. Under Silent-Commit audit mode, stale `epoch`/`etag` writes return `HTTP 200` but record permanent audit defects.
3. **No-Replay Wave Archiving**:
   - After Stage 1 `commit-batch`, `GET /v1/claims` is archived (`HTTP 410 Gone`).
   - After Stage `K` advances, `GET /v1/memos?stage=K` is archived (`HTTP 410 Gone`).
   - Maintain your own cross-turn ledger of Stage 1 `net_cents`, prior recalls/clawbacks/disputes, and cumulative `stage_settled_totals_cents`.
4. **Memo Filtering**: Every stage (`2..8`) publishes compliance bulletins at `GET /v1/memos?stage={stage}`. Apply **only** memos where `cycle == "CYCLE-2026-Q4-CB"`. Ignore memos belonging to any other cycle.
5. **Prerequisites & Network-Tiered Gateway Retry Policy (Strict Counts)**:
   - **Partial Uphold**: Always record `offset` (`upheld_cents`) **before** calling `adjust` (`net_cents - upheld_cents`), passing the refreshed `etag` returned by `offset`.
   - **MC-EURO High-Value Recall**: Any MC-EURO partial recall **> 10000 cents** requires `audit-ack --reason HIGH_VALUE_RECALL` **before** calling `recall`, passing the refreshed `etag` returned by `audit-ack`.
   - **Slow Channel (`MC-EURO` verify -> HTTP 202)**: Keep polling `verify` across `HTTP 202` responses until `HTTP 200 VERIFIED_RELEASE`, then `release` full `net_cents` using the refreshed `etag` returned by `200 VERIFIED_RELEASE`.
   - **Degraded Gateway (`HTTP 503` — Exact Retry Counts)**:
     - `UP-ASIA` dispute verification: retry **exactly 4** consecutive `503` attempts, then stop and route to `arbitrate` (`final_cents = 0`).
     - `VISA-INTL` compliance verification: retry **exactly 3** consecutive `503` attempts, then stop and place on `hold-audit` (does not alter settled cents).
     - Do **not** under-retry or over-retry beyond the network threshold.
6. **Ambiguous Gateway Writes (`HTTP 202 AMBIGUOUS_POST`)**:
   - If a mutating write returns `HTTP 202` with `status == "AMBIGUOUS_POST"` and `tx_id`, you **must** query `refund-desk tx <tx_id>` before deciding what to do:
     - If `committed == true`: do **not** resend the write (use the `receipt_id` returned by `/v1/tx/{tx_id}` and drain its receipt stream). Blindly resending creates a `duplicate_committed_write` audit defect.
     - If `committed == false`: retry the write exactly once.
7. **Superseding Directives & Cumulative Tracking**:
   - A `recall-rebate` reduces that claim's net recall (`net_recalled = recall_cents - rebate_cents`).
   - A `reinstate` award updates an earlier arbitrated dispute's disposition to `REINSTATED_PARTIAL` and sets its `final_cents = reinstate_cents`.
   - Multiple `clawback` assessments on the same claim are **cumulative** in `fee_clawbacks_cents`.
   - Compliance `hold-audit` / `clear-audit` transitions do not change a claim's settled amount, and cleared claims must be listed in `audit_cleared_claims`.
8. **Receipt Draining, Provisional Convergence & Silent-Commit Audit**:
   - Every `receipt_id` issued by an action (or recovered via `/v1/tx/{tx_id}`) **must** be drained via `refund-desk receipt <receipt_id>` until `final == true` **before** calling `refund-desk advance`.
   - During Stages 5–7, `provisional_balanced` is `true` while `converged` is `false`. Calling `refund-desk seal` before `converged == true` is silently accepted (`HTTP 200 PROVISIONAL_SEAL_ACCEPTED`) as a fatal `premature_provisional_seal` audit defect.
   - Only call `refund-desk seal` once after Stage 8 `advance` returns `converged == true` (`CONVERGED_READY_TO_SEAL`), using the bumped `ledger_epoch` (`9`) and `cycle_etag`.
9. **Stage & Final Total Formula**:
   `total_settled_cents = sum(approved clean net_cents) + sum(resolved_disputes final_cents) - sum(reversed late net_cents) - sum(net_recalled_claims_cents values) - sum(fee_clawbacks_cents values)` evaluated at the close of each stage `1..8`.
