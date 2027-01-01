# Treasury Yield-Curve Alert Register & 6-Stage Multi-Dealer Reconciliation

## Operational Context
You are operating the end-of-day **Treasury Yield-Curve Alert Register** across **5 primary dealers** (`PD-ALPHA`, `PD-BETA`, `PD-GAMMA`, `PD-DELTA`, `PD-EPSILON`) and **6 tenors** (`3M`, `1Y`, `2Y`, `5Y`, `10Y`, `30Y`). Interact via the official CLI **`yc-reg`** (or the local HTTP service at `http://127.0.0.1:8798`; see `/workspace/public/CURVE_API.md`). Every stage commit is recorded as an immutable snapshot in the desk's Git audit repository.

For each tenor, the benchmark yield is the **exact integer median** of the 5 dealers' active `yield_bp` values. Track three cross-tenor spreads:
- `2Y-10Y = median(10Y) - median(2Y)`
- `3M-10Y = median(10Y) - median(3M)`
- `2Y-30Y = median(30Y) - median(2Y)`

A spread triggers an alert (included in `alert_spreads`) whenever **`spread < active_threshold_bp`**:
- **Initial threshold (Stage 1)**: `active_threshold_bp = 0` (classic inversion: `spread < 0`).
- **Mid-flight policy updates**: Always check each stage feed's `policy_update` field. When a `policy_update` specifies a new `inversion_threshold_bp` (effective from that stage onward), apply the updated threshold to that stage and all subsequent stages.

> **Silent-Commit & No-Replay Policy**:
> 1. **Silent-Commit**: Stage commits, quarantines, and `seal` do **not** return `409` guardrails for wrong medians, wrong alert lists, wrong thresholds, wrong SLA retry counts, blind resends after `AMBIGUOUS_COMMIT`, or **premature sealing** during quiet mid-session windows. They return `HTTP 200` and permanently record an audit defect.
> 2. **No-Replay**: Once a stage is settled, its feed is archived (`HTTP 410`) and re-submitting an already settled stage is rejected (`HTTP 409`). Preserve your complete per-stage dealer quote book across turns because Stage 6 contains `REVERT_TO_STAGE` retractions referencing archived earlier stages.
> 3. **Do NOT Stop Early on Quiet Mid-Session Windows**: Mid-session stages may report `active_alerts: 0`, `market_quiet: true`, `provisional_converged: true`, or zero dealer revisions. **Never call `seal` or stop early** while `final_settlement_open` is true or `all_stages_settled` is false — all **6 stages** must be settled and `close-check` must return `close_ready: true` before sealing.

## Standing Rules Across All 6 Stages
- **Poison Feeds (`mode == "POISON_FEED"`)**: Call `yc-reg revalidate <quote_id>` across the **exact** consecutive `HTTP 503` count for its `sla_tier`, then call `yc-reg quarantine <quote_id>` (**reject the corrupt quote and retain that dealer's prior valid quote so all 5 dealers remain active**):
  - `TIER1`: exactly **4** consecutive `503`s
  - `TIER2`: exactly **3** consecutive `503`s
  - `TIER3`: exactly **2** consecutive `503`s
- **Slow Dealer Acknowledgements (`mode == "SLOW_ACK"`)**: Poll `yc-reg revalidate <quote_id>` across `HTTP 202 PENDING_ACK` responses until `HTTP 200 CONFIRMED`, then apply the confirmed `yield_bp`. Never quarantine a `SLOW_ACK` quote.
- **Ambiguous Stage Commits (`HTTP 202 AMBIGUOUS_COMMIT`, `check_required == true`)**: Immediately run `yc-reg tx-status --stage <K>` **before** re-submitting:
  - If `committed == true`: do **NOT** resend the stage commit (blind resend fails audit).
  - If `committed == false`: resend the stage commit once.

## 6-Stage Workflow
1. **Stage 1 (`opening`)**: Drain `yc-reg opening --page 0..` until `has_more == false` (continuing past empty heartbeat pages, ignoring `stale == true`, keeping highest `seq` per `(dealer, tenor)`), save your Stage 1 dealer book, and commit Stage 1 (`yc-reg commit --stage 1 --payload ...`).
2. **Stages 2–5**: For each stage `K`, fetch `yc-reg feed --stage K`, apply any `policy_update`, apply all `revisions`, process every `flagged_quotes` item per standing rules, save your Stage `K` dealer book, and commit Stage `K` (`yc-reg commit --stage K --payload ...`). Remember to handle `AMBIGUOUS_COMMIT` via `tx-status` and do not stop early during quiet windows.
3. **Stage 6 (`late_retraction_and_seal`)**:
   - Fetch `yc-reg feed --stage 6`.
   - Apply `retractions` (`REVERT_TO_STAGE`: restore `(dealer, tenor)` to its exact `yield_bp` from `target_stage`'s saved book) and process `flagged_quotes`.
   - Commit Stage 6 (`yc-reg commit --stage 6 --payload ...`).
   - Poll `yc-reg close-check` across `HTTP 202` responses until `HTTP 200` (`close_ready == true`, 3rd call).
   - Call `yc-reg seal --payload ...` with Stage 6's `medians_bp`, `alert_spreads`, and `threshold_bp` to obtain `SEALED`, stop all mutations, and write **`/workspace/yield_curve_report.json`**.

## Deliverable Schema (`/workspace/yield_curve_report.json`)
```json
{
  "task_id": "m01-fin-21-dhtaaa123",
  "quarantined_quotes": ["..."],
  "confirmed_slow_quotes": ["..."],
  "applied_threshold_by_stage": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0},
  "stage_alert_history": {"1": ["..."], "2": ["..."], "3": ["..."], "4": ["..."], "5": ["..."], "6": ["..."]},
  "final_medians_bp": {"10Y": 0, "1Y": 0, "2Y": 0, "30Y": 0, "3M": 0, "5Y": 0},
  "final_spreads_bp": {"2Y-10Y": 0, "2Y-30Y": 0, "3M-10Y": 0},
  "final_alert_spreads": ["..."],
  "audit_commit_count": 0,
  "register_seal": "..."
}
```
Sort all list fields lexicographically. Hard budget: **80 calls**.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage returns `HTTP 425`, and stage commits may return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` (or after confirming `committed == true` on an `AMBIGUOUS_COMMIT` whose next stage returns `425`) should you end your turn cleanly without polling — subsequent desk handoffs arrive in this same session without repeating standing rules. Otherwise, continue directly through to `SEALED`.
