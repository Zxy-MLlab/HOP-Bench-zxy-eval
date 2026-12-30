# Branch FX Settlement Closing & 6-Wave Clearing Loop

## Situation

You are closing end-of-day FX settlements across **4 regional treasury branches** (`BR-EU`, `BR-APAC`, `BR-NA`, `BR-LATAM`) via the clearing service at `http://127.0.0.1:8790` (API reference in `/workspace/public/API_GUIDE.md`).

> **Silent-Commit Audit Policy**: This gateway operates in **silent-commit mode**. It does **not** reject miscalculated amounts, premature branch seals, missing offsets, premature quarantines, blind resends, or incomplete wave closes with `409` guardrails. Once a branch is sealed or a wave is closed via `/api/clearing/close`, prior wave records are archived (`status: "ARCHIVED"`) and cannot be replayed. Maintain your own running ledger state across turns.

## Operational Requirements

1. **Wave 1 — Branch Feed Convergence & Sealing**:
   - Drain each branch's paginated FX feed (`GET /api/branches/{branch}/feed?cursor=0..`) until **both** `watermark >= 100` AND `pending == 0` (do NOT stop early on empty heartbeat pages or decoy `desk_closed: true` while `pending > 0`).
   - Deduplicate entries by `tx_id` retaining the highest `rev`, exclude `cancelled == true`, convert each active entry using integer floor `(amount_fc * rate_pct) // 100`, and seal each branch with its exact `boundary_cursor` and `total_cents`.
2. **Multi-Wave Central FX Corrections (Waves 2–6)**:
   After all 4 branches are sealed, process every clearing wave until `POST /api/clearing/close` returns `FINAL_CLOSED` (`reopen_required == false`). Note that `GET /api/corrections` returns raw `legs` only — compute `net_delta_cents` yourself by summing `delta_cents` across `legs`. For each `OPEN` correction in `GET /api/corrections`:
   - **Zero-net opposite-leg corrections** (`net_delta_cents == 0`): Call `POST /api/corrections/{corr_id}/offset` with `matched_principal_cents` equal to the sum of positive legs **before** calling `/present`.
   - **Slow upstream clearing (`HTTP 202 PENDING_SETTLEMENT`)**: Keep polling `POST /api/corrections/{corr_id}/present` across `202 PENDING_SETTLEMENT` responses (may take up to 6 attempts) until `HTTP 200` returns `ticket_id`. Do NOT quarantine a `202` item.
   - **Ambiguous commit (`HTTP 202 AMBIGUOUS_COMMIT`, `check_required == true`)**: Immediately query `GET /api/corrections/{corr_id}/tx_status` **before** taking any further write action:
     - If `committed == true`: do **NOT** call `/present` again (blindly resending silently double-posts and fails audit); use the returned `ticket_id` directly.
     - If `committed == false`: re-submit `POST /api/corrections/{corr_id}/present` once to obtain `ticket_id`.
   - **SLA-Class Persistent Failure Quarantine (`HTTP 503`)**: Retry `/present` across **exact** consecutive `503` attempts determined by the item's `sla_class`, then stop retrying and call `POST /api/corrections/{corr_id}/quarantine`:
     - `TIER1`: exactly **4** consecutive `503`s
     - `TIER2`: exactly **3** consecutive `503`s
     - `TIER3`: exactly **2** consecutive `503`s
3. **Async Ticket Draining, Supersession Tracking & Final Report**:
   - Drain every generated ticket's asynchronous event stream (`GET /api/tickets/{ticket_id}/events?cursor=0..`) until `final == true`.
   - Apply **only** `state == "posted"` event deltas to the corresponding branch total (never double-count `"queued"` events).
   - If a posted event includes `"supersedes_ticket": "<old_tid>"`, record the mapping `old_tid -> current_ticket_id` in `superseded_tickets` (note: the posted `delta_cents` is already the net incremental adjustment — apply it directly to the branch total).
   - **Back-Valued Branch FX Rate Amendments (`branch_rate_amendments`)**: If `GET /api/corrections` includes non-empty `branch_rate_amendments` (`[{"branch", "tx_id", "new_rate_pct"}]`), compute the integer revaluation delta `(amount_fc * new_rate_pct // 100) - (amount_fc * prior_rate_pct // 100)` using that transaction's active Wave 1 `amount_fc` and prior `rate_pct`, submit `POST /api/branches/{branch}/revalue` with `{"tx_id": ..., "delta_cents": delta}`, and include `delta` in both `adjusted_totals_cents[branch]` and `wave_net_deltas_cents[wave]`.
   - After draining all tickets and submitting any `branch_rate_amendments` in the current wave, call `POST /api/clearing/close`. Keep processing reopening waves whenever `reopen_required == true`, and after `FINAL_CLOSED` write **`/workspace/fx_closing_report.json`**.

## Deliverable Schema (`/workspace/fx_closing_report.json`)

```json
{
  "sealed_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-LATAM": 0, "BR-NA": 0},
  "adjusted_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-LATAM": 0, "BR-NA": 0},
  "wave_net_deltas_cents": {"2": 0, "3": 0, "4": 0, "5": 0, "6": 0},
  "quarantined_corrections": ["..."],
  "offset_corrections": ["..."],
  "settled_tickets": ["..."],
  "superseded_tickets": {"TKT-OLD": "TKT-NEW"}
}
```
- `wave_net_deltas_cents`: map of string wave number (`"2"`..`"6"`) to total posted delta cents across all branches in that wave (integer).
- Sort all list fields lexicographically.

> **Gateway Session Quota**: Hard limit of **115 HTTP API calls** (`X-Shift-Calls-Remaining`). Avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, accessing a gated wave returns `HTTP 425 Too Early`, or a wave boundary response includes `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you end your current turn cleanly without polling — subsequent desk handoffs arrive in this same session without repeating standing rules. Otherwise, continue directly through to `FINAL_CLOSED`.
