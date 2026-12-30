# Multi-Currency Collateral Waterfall Policy (6-Wave Clearing)

1. **Eligibility & FX Valuation**:
   - From `/workspace/inbox/refund_batch.csv`, keep only rows with `verified == "Y"` and `status == "OPEN"`.
   - Convert every claim's `amount_fc` to USD cents using live rates (`GET /api/fx_rates`): `usd_cents = floor(amount_fc * rate_pct / 100)`.
   - Whenever an FX rate changes in a later wave, every currently `FUNDED` claim in that currency **must** be updated via `POST /api/claims/{id}/reprice` (`{"usd_cents": new_usd}`) — including claims belonging to a quarantined merchant.
2. **Effective Collateral Limit**:
   - Tier haircuts: `A = 500 bp`, `B = 1200 bp`, `C = 2500 bp`.
   - `effective_limit_usd = floor(collateral_usd_cents * (10000 - haircut_bp) / 10000)`.
   - Sum of `funded_usd` for each merchant must never exceed `effective_limit_usd`.
3. **Strict Head-of-Line Priority, Atomic Offset Pairs & Work-Conserving Rule**:
   - Claims are ordered per merchant by ascending `(priority, claim_id)`. Partial funding is not allowed.
   - Eligible non-cancelled claims sharing a `linked_offset_group` (`GRP-1`, `GRP-2`) are atomic: **both** legs must be `FUNDED` or **both** legs must be `DEFERRED`.
   - An offset-group claim deferred because its atomic pair cannot fit at its priority rank on both merchants does **not** block lower-priority solo claims on either merchant.
   - **Preemption on Collateral Increase**: If a later wave increases collateral so that an earlier deferred higher-priority atomic offset pair now fits at its priority rank on **both** merchants (even if doing so requires unwinding a lower-priority claim on one of the two merchants), you **must** unwind the lower-priority claim, defer it, and fund both legs of the higher-priority offset pair.
   - **Cascading Unwind on Collateral Drop**: If a collateral cut or tier downgrade causes an atomic offset leg to exceed its merchant's limit, you must unwind & defer **both** legs of that offset pair.
   - **Work-conserving**: Do not leave any non-quarantined solo claim or feasible offset pair deferred if it fits at its priority rank.
   - Unwinding a funded claim requires calling `POST /api/claims/{id}/unwind` first, then `/defer` or `/cancel`.
4. **SLA-Tiered Counterparty Audit Quarantine (Strict Retry Counts)**:
   - Each entry in `collateral_audits_required` specifies `merchant_id` and `audit_tier` (`STANDARD` or `EXPEDITED`):
     - `STANDARD` audit: call `verify_collateral` for **exactly 3** consecutive `HTTP 503` responses, then call `quarantine_collateral`.
     - `EXPEDITED` audit: call `verify_collateral` for **exactly 2** consecutive `HTTP 503` responses, then call `quarantine_collateral`.
   - Do **not** under-retry or over-retry. Quarantine freezes **new funding** for that merchant while still requiring unwinds (if over limit) and FX repricing on already-funded claims!
5. **Ambiguous Gateway Writes (`HTTP 202 AMBIGUOUS_ACTION`)**:
   - If `/fund` or `/unwind` returns `HTTP 202` with `status == "AMBIGUOUS_ACTION"` and `tx_id`, you **must** query `GET /api/tx/{tx_id}` before deciding what to do:
     - If `committed == true`: do **not** resend the write (duplicate write is an audit violation).
     - If `committed == false`: retry the write exactly once.
6. **Simultaneous Cancellation + FX Shock Ordering**:
   - Whenever a wave announces **both** `claim_cancellations` and `fx_revisions`, you **must** unwind and cancel every cancelled claim **before** calling `/reprice` on any claim in the revised currency.
7. **Finality Polling & Zero Server-Side Guardrails**:
   - In Wave 6 (`finality_check_required == true`), poll `POST /api/clearing/verify_finality` across `HTTP 202` responses until `HTTP 200` (`ready == true`, 4th poll) before calling `POST /api/cutoffs/final`.
   - The clearing engine **does not reject** premature cutoff closes, wrong audit retry counts, duplicate writes, stale FX prices, or wrong Wave 6 ordering with `409` — every wave snapshot (`1..6`) and standing rule is audited post-closing.
