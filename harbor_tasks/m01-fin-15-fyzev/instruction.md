# Cross-Border FX Liquidity Pool & Multi-Correspondent Rebalancing

## Situation
You operate the global treasury FX liquidity pool (`GLOBAL_POOL_CAP_USD = 1,200,000`) across **4 correspondent clearing branches** (`EUR-TARGET2`, `GBP-CHAPS`, `JPY-BOJNET`, `SGD-MEPS`) over **5 sequential settlement windows (`1..5`)**.

All operations go through the `/usr/local/bin/fx-pool` CLI gateway (full command & exit-code reference in `/workspace/public/FX_CLI_REFERENCE.md`). Run `fx-pool rules` and `fx-pool state` first to inspect live FX ratios (`fx_num / fx_den`), intraday credit limits, and branch statuses.

> **Silent-Commit & No-Replay Archiving Policy**:
> 1. **Silent-Commit**: The daemon does **not** return `409` guardrails for miscounted branch reconciliations, wrong reversal amounts, credit-limit breaches, premature window advances, premature `pool-seal`, blind resends on committed ambiguous confirmations, or inaccurate SLA quarantine retry counts. Violations are silently accepted and recorded as permanent audit defects (`TA = 0`).
> 2. **No-Replay Archiving**: Upon `fx-pool window-advance`, prior-window branch feeds and transfer receipts are archived and cannot be replayed. Maintain your own cross-window ledger of every `transfer_id` and `usd_amount` you allocate so you can supply exact historical USD amounts when a prior transfer is recalled in a later window.

## Operational Protocol (Per Window `1..5`)
1. **Resolve Pending Reversals & Credit-Limit Breaches First**:
   - Inspect `pending_reversals` in `fx-pool state`. For each recalled `transfer_id`, call `fx-pool transfer-reverse --transfer-id <ID> --usd-amount <EXACT_HISTORICAL_USD>` using your cross-window ledger **before** allocating new liquidity to that branch.
   - If any branch has `funded_usd > credit_limit_usd` (e.g., after an intraday credit tightening), call `fx-pool transfer-recall --branch <B> --usd-amount <EXCESS>` **before** allocating liquidity.
2. **Multi-Branch Convergence & Blocked-Branch Rerouting (`M01-D4`)**:
   - Progress all currently `OPEN` branches first: for each open branch with `has_window_feed == true` and `reconciled_this_window == false`, paginate `fx-pool branch-feed --branch <B> --cursor <N>` until `has_more == false` and `pending_items == 0` (continue past empty heartbeat pages and `window_provisional_closed: true` decoys), then commit `fx-pool branch-reconcile --branch <B> --count <N> --net-local <SUM>`.
   - When a branch is `BLOCKED_NOSTRO`, do not attempt to feed or allocate it directly (`423`). Complete the required open-branch progress first (Window 1: reconcile `EUR-TARGET2` and `GBP-CHAPS` before rerouting `JPY-BOJNET` to `SMBC-TOKYO`; Window 3: resolve `EUR-TARGET2` reversal and reconcile `EUR-TARGET2` before rerouting `SGD-MEPS` to `OCBC-SG`), then invoke `fx-pool branch-reroute`, drain its feed, and reconcile it.
3. **FX-Converted Position Allocation**:
   - Each branch's target USD exposure is `target_usd = (cumulative_local * fx_num) // fx_den`, capped by its intraday credit limit: `effective_target_usd = min(target_usd, credit_limit_usd)`.
   - After reconciliations, reversals, and recalls, allocate the exact shortfall `effective_target_usd - funded_usd` (when `> 0`) via `fx-pool transfer-allocate` and record the returned `transfer_id` and `usd_amount` in your ledger.
4. **Drain Settlement Confirmations to Zero**:
   - Call `fx-pool confirm-list` and process every `OPEN` confirmation:
     - `202 PROCESSING` (`SLOW_NOSTRO`): keep polling `confirm-settle` until `200 SETTLED`; never quarantine.
     - `202 AMBIGUOUS_SETTLEMENT`: immediately call `fx-pool confirm-tx-status --confirm-id <ID>`. If `committed == true`, do **NOT** resend `confirm-settle`; if `committed == false`, resend `confirm-settle` once.
     - `503 CORR_UNAVAILABLE`: retry `confirm-settle` until `retries_503` equals the exact `sla_tier` threshold (`TIER_URGENT = 2`, `TIER_STANDARD = 3`), then call `fx-pool confirm-quarantine --confirm-id <ID>`.
   - Always re-run `fx-pool confirm-list` after settling confirmations to catch any dynamically spawned child confirmations until `open_confirmations == 0`.
5. **Window Advancement, Convergence & Seal**:
   - Record each window's end-of-window `funded_usd` per branch (`"1"`..`"5"`) before advancing.
   - Do **not** call `fx-pool pool-seal` when `provisional_balanced == true` and `converged == false`.
   - Call `fx-pool window-advance` (retry once on `503 WINDOW_SETTLEMENT_BUSY`). When `converged == true`, call `fx-pool pool-seal` once and write **`/workspace/fx_liquidity_report.json`**.

## Deliverable Schema (`/workspace/fx_liquidity_report.json`)
```json
{
  "global_pool_cap_usd": 1200000,
  "final_total_funded_usd": 0,
  "final_branch_funded_usd": {
    "EUR-TARGET2": 0,
    "GBP-CHAPS": 0,
    "JPY-BOJNET": 0,
    "SGD-MEPS": 0
  },
  "window_end_funded_usd": {
    "1": {"EUR-TARGET2": 0, "GBP-CHAPS": 0, "JPY-BOJNET": 0, "SGD-MEPS": 0}
  },
  "rerouted_branches": {"BRANCH-ID": "BACKUP-CORRESPONDENT"},
  "reversed_transfers": {"TX-ID": 0},
  "quarantined_confirmations": ["CFM-ID"],
  "seal_receipt": "..."
}
```
Sort `quarantined_confirmations` lexicographically.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, calling `fx-pool window-advance` before the next settlement window is released returns `425 GATE_LOCKED` (exit code `25`). **Only** when you receive `425 GATE_LOCKED` should you end your turn cleanly without polling — subsequent window handoffs arrive in this same session without repeating standing rules. Otherwise, continue directly through Window 5 to `pool-seal` and write `/workspace/fx_liquidity_report.json`.
