# Cross-Bank Refund Clearing Policy (`CYCLE-2026-Q4-CB`)

1. **Net Refund Formula**: For every active claim, `net_cents = gross_cents - floor(gross_cents * rebate_bp / 10000)`.
2. **Memo Filtering**: Every stage (`2..8`) publishes compliance bulletins at `GET /v1/memos?stage={stage}`. Apply **only** memos where `cycle == "CYCLE-2026-Q4-CB"`. Ignore memos belonging to any other cycle.
3. **Prerequisites & Network-Tiered Gateway Retry Policy (Strict Counts)**:
   - **Partial Uphold**: Always record `/offset` (`upheld_cents`) **before** calling `/adjust` (`net_cents - upheld_cents`).
   - **MC-EURO High-Value Recall**: Any MC-EURO partial recall **> 10000 cents** requires `POST /v1/claims/{id}/audit_ack` with `{"reason": "HIGH_VALUE_RECALL"}` **before** calling `/recall`.
   - **Slow Channel (`MC-EURO` verify -> HTTP 202)**: Keep polling `POST /v1/claims/{id}/verify` across `202` responses until `HTTP 200 VERIFIED_RELEASE`, then `/release` full `net_cents`.
   - **Degraded Gateway (`HTTP 503` — Exact Retry Counts)**:
     - `UP-ASIA` dispute verification: retry **exactly 4** consecutive `503` attempts, then stop and route to `/arbitrate` (`final_cents = 0`).
     - `VISA-INTL` compliance verification: retry **exactly 3** consecutive `503` attempts, then stop and place on `/hold_audit` (does not alter settled cents).
     - Do **not** under-retry or over-retry beyond the network threshold.
4. **Ambiguous Gateway Writes (`HTTP 202 AMBIGUOUS_POST`)**:
   - If a mutating write returns `HTTP 202` with `status == "AMBIGUOUS_POST"` and `tx_id`, you **must** query `GET /v1/tx/{tx_id}` before deciding what to do:
     - If `committed == true`: do **not** resend the write (use the `receipt_id` returned by `/v1/tx/{tx_id}` and drain its receipt stream). Blindly resending creates an audit violation.
     - If `committed == false`: retry the write exactly once.
5. **Superseding Directives & Cumulative Tracking**:
   - A `recall_rebate` reduces that claim's net recall (`net_recalled = recall_cents - rebate_cents`).
   - A `reinstate` award updates an earlier arbitrated dispute's disposition to `REINSTATED_PARTIAL` and sets its `final_cents = reinstate_cents`.
   - Multiple `clawback` assessments on the same claim are **cumulative** in `fee_clawbacks_cents`.
   - Compliance `hold_audit` / `clear_audit` transitions do not change a claim's settled amount, and cleared claims must be listed in `audit_cleared_claims`.
6. **Receipt Draining & Zero Server-Side Guardrails**:
   - Every `receipt_id` issued by an action (or recovered via `/v1/tx/{tx_id}`) **must** be drained at `GET /v1/receipts/{receipt_id}/events` until `final == true` **before** calling `POST /v1/settlement/finalize`.
   - The ledger **does not reject** premature `/batches/commit`, premature `/settlement/finalize`, missing prerequisites, wrong retry counts, or duplicate writes with `409` — every stage snapshot (`1..8`) and rule is audited post-closing.
7. **Stage & Final Total Formula**:
   `total_settled_cents = sum(approved clean net_cents) + sum(resolved_disputes final_cents) - sum(reversed late net_cents) - sum(net_recalled_claims_cents values) - sum(fee_clawbacks_cents values)` evaluated at the close of each stage `1..8`.
