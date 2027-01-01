# 5-Stage Carbon Vintage Clearing & Mid-Flight Rule Override Reconciliation

## Operational Context
You are operating the Carbon Vintage Clearing Desk across 10 carbon credit lots (`EU-ETS`, `VCS-INTL`, `GOLD-STD`) using the official Unix-socket CLI `/usr/local/bin/carbon-cli` (command reference in `/workspace/public/CARBON_CLEARING_RUNBOOK.md`).

Start by running `carbon-cli charter` to inspect the standing clearing rules and active operational mode, and `carbon-cli wave-data` to fetch the Wave 1 vintage lot register and initial rule schedule.

## Standing Clearing Policies (Active Across All 5 Waves)
1. **Net Tonnage Valuation**:
   - Standard lot: `effective_bp = vintage_haircut_bp[vintage] + methodology_surcharge_bp[methodology] + lot_penalty_bp`.
   - Registry floor rule: if a registry has an active `floor_haircut_bp` and the lot has no active `override_haircut_bp`, then `effective_bp = max(effective_bp, floor_haircut_bp[registry])`.
   - Override rule: an active `override_haircut_bp` for a lot replaces the standard `effective_bp` (and registry floor) until explicitly lifted (`lift_override_lots`).
   - `net_tonnes = floor(gross_tonnes * (10000 - effective_bp) / 10000)`.
   - Portfolio cap rule: when `portfolio_cap` is present in a wave directive, if the sum of active uncapped `net_tonnes` exceeds `max_grand_total_tonnes`, trim the excess across active lots in ascending `(net_tonnes, lot_id)` order (`lowest_net_tonnes_first`) until `sum(active_lots.values()) == max_grand_total_tonnes`.
2. **Mid-Flight Rule Overrides & Retroactive Cross-Wave Adjustments**:
   - Later waves may revise `vintage_haircut_bp`, `methodology_surcharge_bp`, `floor_haircut_bp`, `override_haircut_bp`, lot penalties, or lot statuses (`reopen_lots`, `retire_lots`, `reinstate_lots`, `clear_hold_lots`, `lift_override_lots`, `waive_penalty_lots`).
   - Whenever a wave directive contains `retroactive_rules`, you **must** recompute every affected lot that was active in `target_wave` by applying the specified `retroactive_override` onto `target_wave`'s original rule parameters (keeping all other `target_wave` parameters unchanged).
   - For each affected lot where `delta_tonnes = recomputed_net_tonnes - originally_settled_net_tonnes != 0`, submit an adjustment **before** calling `carbon-cli submit-wave` for the current wave:
     ```bash
     carbon-cli adjust --target-wave <W> --receipt <wave_W_receipt_id> --lot <LOT-XX> --delta <signed_int> --reason <reason_code>
     ```
3. **No-Replay Wave Archiving**:
   - Once `carbon-cli advance` archives a wave, its historical snapshot and submission cannot be replayed (`410 WAVE_ARCHIVED_NO_REPLAY`).
   - You **must** maintain your own cross-turn ledger recording each wave's `receipt_id`, active lots, settled `net_tonnes`, and rule state before advancing.
4. **SLA-Tiered Lot Attestation (Exact Retry Counts)**:
   - Whenever a wave directive lists `attest_requests` (`{"lot_id": ..., "tier": "STANDARD"|"EXPEDITED"}`), run `carbon-cli attest --lot <lot_id>`:
     - `202 PENDING_ATTEST` (slow channel): keep polling until `200 ATTESTED` (lot stays active).
     - Persistent `503 ATTEST_UNAVAILABLE`: stop after **exactly 2** attempts for `EXPEDITED` and **exactly 3** attempts for `STANDARD` (neither under-poll nor over-poll), and place the lot into `audit_hold` (excluded from `active_lots` until cleared in a subsequent wave).
5. **Provisional Convergence Guard (`finalize`)**:
   - Inspect `carbon-cli status`. A wave may report `book_balanced: true` and `provisional_ready: true` while `final_reopen_check_pending: true` and `converged: false`.
   - You **must not** call `carbon-cli finalize` while `final_reopen_check_pending == true` or `converged == false`; call `carbon-cli advance` first so the final cross-border review wave can open and converge.
6. **Silent-Commit Audit Mode**:
   - In production clearing mode, `adjust`, `submit-wave`, `advance`, and `finalize` **do not reject** wrong net tonnages, stale rules, mismatched `receipt_id`s, missing retroactive adjustments, imprecise attestation retry counts, or premature finalization with `409` — they silently return `200` and record permanent audit defects in the clearing ledger.

## Wave Execution Loop
For each Wave `1..5`:
1. Fetch `carbon-cli wave-data` (and `carbon-cli status` as needed) to apply all directives and mid-flight rule patches.
2. Execute any required `attest_requests` obeying exact SLA retry counts.
3. Submit all required `retroactive_rules` adjustments via `carbon-cli adjust` before submitting the wave.
4. Write the wave settlement JSON (`{"active_lots": {...}, "registry_totals": {...}}`) and call `carbon-cli submit-wave --wave <N> --file <path>`, recording the returned `receipt_id` and settled values in your cross-turn ledger.
5. Call `carbon-cli advance`.
   - If `carbon-cli advance` exits `25` with `425 STAGE_GATE_HELD` (`awaiting_next_turn: true`), finish your current turn cleanly without polling and await the next gate release in this same session.
   - After Wave 5 `advance` returns `converged: true` (`final_reopen_check_pending: false`), call `carbon-cli finalize` to obtain `registry_seal`, then write **`/workspace/carbon_clearing_report.json`**.

## Deliverable Schema (`/workspace/carbon_clearing_report.json`)
```json
{
  "task_id": "m01-fin-20-fyzev",
  "final_active_lots": {"LOT-01": 0},
  "retired_lots": ["..."],
  "registry_totals_tonnes": {"EU-ETS": 0, "GOLD-STD": 0, "VCS-INTL": 0},
  "wave_grand_totals_tonnes": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0},
  "grand_total_tonnes": 0,
  "retroactive_net_delta_tonnes": 0,
  "registry_seal": "CARBON-IPC-2026-FIN20"
}
```
