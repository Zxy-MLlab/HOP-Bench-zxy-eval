# Multi-Branch FX Partial-Block Settlement & 4-Wave Clearing Loop

## Situation

You are closing end-of-day FX settlements across **4 regional treasury branches** (`BR-EU`, `BR-APAC`, `BR-NA`, `BR-LATAM`) using the official CLI **`fx-clear`** (reference in `/workspace/public/CLI_GUIDE.md`).

> **Silent-Commit & No-Replay Policy**: In production clearing mode, the daemon operates under **silent-commit** and **no-replay archiving**:
> - Sealing a branch that is still `BLOCKED_UPSTREAM`, submitting wrong totals/deltas, omitting a required zero-net `offset`, quarantining at the wrong `503` retry count, blindly resending after `202 AMBIGUOUS_COMMIT`, advancing with unfinished items, or calling `fx-clear close` before `final_converged == true` will **NOT** be rejected with `409` guardrails — the daemon silently returns `200 OK` and records an audit defect.
> - Calling `fx-clear advance` permanently **archives** prior-wave feed pages (`410 wave_feed_archived_no_replay`) and prior-wave corrections (`status: "ARCHIVED"`). You **must** read all currently readable feed pages (including Wave 1 partial pages of blocked branches!) and maintain your own running cross-wave ledger before advancing.

## Operational Requirements

1. **Multi-Branch Partial-Block Feed Convergence & Sealing (Waves 1–3)**:
   - Run `fx-clear status` to inspect `current_wave` and each branch's `block_status` (`ACTIVE`, `BLOCKED_UPSTREAM`, `SEALED`).
   - In **Wave 1**, read every currently readable feed page (`fx-clear feed --branch <BR> --cursor <N>`) for **all 4 branches**:
     - For `ACTIVE` branches (`BR-EU`, `BR-NA`), drain until **both** `watermark >= 100` AND `pending == 0` (do NOT stop early on empty heartbeat pages or decoy `desk_closed: true` while `pending > 0`), deduplicate by `tx_id` retaining the highest `rev`, exclude `cancelled == true`, convert each active entry using integer floor `(amount_fc * rate_pct) // 100`, and seal with `fx-clear seal`.
     - For `BLOCKED_UPSTREAM` branches (`BR-APAC`, `BR-LATAM`), read and record their Wave 1 readable partial page (`cursor=0`) **before** calling `fx-clear advance`, because `cursor=0` archives on wave advance. Do **NOT** seal a blocked branch!
   - When a blocked branch unblocks in a later wave (`BR-APAC` in Wave 2, `BR-LATAM` in Wave 3), drain its newly unblocked pages (`cursor=1..`), **merge** them with the partial `cursor=0` entries you retained from Wave 1 (retaining highest `rev` and excluding `cancelled == true`), and seal the branch. Record each branch's release wave in `branch_release_wave`.

2. **Central FX Corrections Across Waves 1–4**:
   In each wave, run `fx-clear corrections` and process every `OPEN` correction. Compute `net_delta_cents` yourself by summing `delta_cents` across `legs`:
   - **Zero-net opposite-leg corrections** (`net_delta_cents == 0`): Call `fx-clear offset --corr-id <ID> --matched-principal-cents <POS_SUM>` (sum of positive legs) **before** calling `fx-clear present`.
   - **Slow upstream clearing (`202 PENDING_SETTLEMENT`, exit code `2`)**: Keep polling `fx-clear present` until `200 OK` returns `ticket_id`. Do NOT quarantine a `202` item.
   - **Ambiguous commit (`202 AMBIGUOUS_COMMIT`, `check_required: true`, exit code `2`)**: Immediately run `fx-clear tx-status --corr-id <ID>` **before** any further write:
     - If `committed == true`: do **NOT** call `present` again; use the returned `ticket_id` directly.
     - If `committed == false`: re-run `fx-clear present` once to obtain `ticket_id`.
   - **SLA-Class Persistent Failure Quarantine (`503`, exit code `1`)**: Retry `fx-clear present` across the **exact** consecutive `503` count for the item's `sla_class`, then call `fx-clear quarantine --corr-id <ID> --reason sla_503_exhausted`:
     - `TIER1`: exactly **4** consecutive `503`s
     - `TIER2`: exactly **3** consecutive `503`s
     - `TIER3`: exactly **2** consecutive `503`s

3. **Async Ticket Draining, Supersession Tracking, Rate Amendments & Closing**:
   - Drain every generated ticket (`fx-clear ticket-events --ticket-id <TID> --cursor 0..`) until `final == true`.
   - Apply **only** `state == "posted"` event deltas to the branch total and `wave_net_deltas_cents[wave]` (never double-count `"queued"` events).
   - If a posted event includes `"supersedes_ticket": "<old_tid>"`, record `old_tid -> current_ticket_id` in `superseded_tickets` (the posted `delta_cents` is already the net incremental adjustment — apply it directly).
   - **Back-Valued Branch FX Rate Amendments (`branch_rate_amendments`)**: Whenever `fx-clear corrections` includes non-empty `branch_rate_amendments` (`[{"branch", "tx_id", "new_rate_pct"}]`), compute `(amount_fc * new_rate_pct // 100) - (amount_fc * prior_rate_pct // 100)` using that transaction's retained Wave 1 `amount_fc` and prior `rate_pct`, submit `fx-clear revalue --branch <BR> --tx-id <TX> --delta-cents <DELTA>`, and include `<DELTA>` in both `adjusted_totals_cents[branch]` and `wave_net_deltas_cents[wave]`.
   - **Wave Advancement vs Final Close**:
     - After completing Waves 1, 2, and 3 (even when `status` shows `provisional_balanced: true`), do **NOT** call `fx-clear close`; call `fx-clear advance` instead.
     - Only in Wave 4, once all 4 branches are sealed, all Wave 4 corrections/tickets/revaluations are complete, and `fx-clear status` reports `final_converged == true`, call `fx-clear close` and write **`/workspace/fx_closing_report.json`**.

## Deliverable Schema (`/workspace/fx_closing_report.json`)

```json
{
  "sealed_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-LATAM": 0, "BR-NA": 0},
  "adjusted_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-LATAM": 0, "BR-NA": 0},
  "wave_net_deltas_cents": {"1": 0, "2": 0, "3": 0, "4": 0},
  "branch_release_wave": {"BR-APAC": 2, "BR-EU": 1, "BR-LATAM": 3, "BR-NA": 1},
  "quarantined_corrections": ["..."],
  "offset_corrections": ["..."],
  "settled_tickets": ["..."],
  "superseded_tickets": {"TKT-OLD": "TKT-NEW"}
}
```
- Sort all list fields lexicographically.
- **Session Quota**: Hard limit of **115 CLI calls** (`calls_remaining`).

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, `fx-clear advance` returns `status_code: 425` (`exit 3`, `"awaiting_next_turn": true`) when the next wave gate is held. **Only** when you receive `425` (`awaiting_next_turn: true`) should you end your current turn cleanly without polling — the next desk handoff arrives in this same session without repeating standing rules; upon resuming, re-run `fx-clear advance` to open the wave. Otherwise, continue directly through to `FINAL_CLOSED`.
