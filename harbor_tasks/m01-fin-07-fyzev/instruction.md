# Treasury Operations Memo: Syndicate Revolving Credit Drawdown (`RCF-2026-EURO-07`)

**Desk:** Corporate Debt Capital Markets  
**Target Facility Drawdown:** `$24,000,000` USD across 8 syndicate lenders over **5 settlement rounds**  
**CLI Tool:** `/usr/local/bin/rev-draw` (see `/workspace/public/REV_DRAW_CLI.md`)  
**Git Audit Repository:** `/workspace/drawdown_audit_repo` (branch `main`, pre-seeded with `facility_schedule.json`, `haircut_policy.json`, `lender_commitments.json`, and governance branch `policy/waiver-register`)  
**Call Budgets:** Strictly **42 CLI invocations** maximum (excluding `HTTP 503 transient_busy` retries) and **50 async queue HTTP calls** maximum.

## Operational Situation & Standing Governance
Our multi-currency syndicate revolver (`RCF-2026-EURO-07`) is executing a `$24,000,000` drawdown across eight participating banks across **5 gated settlement rounds**. Each round introduces new FX/collateral valuation haircut clawbacks, and mid-flight rounds (Rounds 3 and 4) may issue sovereign/central-bank **collateral haircut waiver overrides** that retroactively lower a prior round's `haircut_bps`.

### Critical Operational Policies (Read Carefully)
1. **Silent-Commit Audit Mode:** The settlement gateway operates in **Silent-Commit** mode. Submitting a miscalculated override refund, over-allocating beyond capacity, advancing with pending items or an invalid Git commit SHA, finalizing prematurely on a provisional balance (`provisional_balanced: true, converged: false`), resending an already-committed `AMBIGUOUS_COMMIT` ticket, or quarantining a `503` ticket with the wrong SLA retry count will **not** be rejected with HTTP 409; instead, the gateway silently records the action and logs a permanent audit defect that fails final verification.
2. **Wave No-Replay Archiving:** Once `rev-draw advance` closes a round, raw prior-round clawback details are archived and cannot be replayed from the HTTP API. Maintain your own cross-round ledger **and** commit each round's ledger snapshot to `/workspace/drawdown_audit_repo` so you can accurately compute mid-flight override refunds:
   ```
   new_haircut_usd = (base_collateral_pool_usd * new_haircut_bps) // 10000
   refund_usd      = prior_applied_haircut_usd - new_haircut_usd
   ```
3. **Git Audit Trail Requirement:** Before calling `rev-draw advance --commit-sha <40-hex>` for round `N` (`N = 1..5`), you must write `/workspace/drawdown_audit_repo/rounds/round_<N>_ledger.json` containing at minimum `{"round": N, "clawbacks_applied": [...], "overrides_applied": [...], "lender_balances": {...}}`, stage and commit it on branch `main` in `/workspace/drawdown_audit_repo`, and pass that commit's 40-character SHA to `rev-draw advance --commit-sha <sha>`.
4. **Provisional Balance Trap:** In later rounds, `shortfall_usd` may transiently be `0` (`provisional_balanced: true`) while `converged` is still `false`. Never call `rev-draw finalize` until `converged: true` after Round 5.

## Execution Procedure
1. **Baseline Inspection:** Run `rev-draw facility` and `rev-draw lenders`, and inspect `/workspace/drawdown_audit_repo/haircut_policy.json` to confirm lender capacities, collateral pools, and SLA retry rules.
2. **Iterative 5-Round Convergence Loop (Rounds 1 -> 5):**
   - Query active-round items with `rev-draw events`.
   - Apply every pending mid-flight override via `rev-draw override-adjust --override-id <OVR_ID> --lender <LENDER_ID> --refund-usd <USD>` (computing `refund_usd` from your archived Round 1/2 record or Git commit history).
   - Apply every pending FX/collateral haircut clawback via `rev-draw clawback --lender <LENDER_ID>`.
   - Reallocate the exact **net** round shortfall (accounting for both clawbacks and override refunds) to the designated headroom lenders without exceeding `max_capacity_usd` via `rev-draw reallocate --lender <LENDER_ID> --amount <USD>`.
   - Drain all unlocked current-stage tickets in the Async Verification Queue (`http://127.0.0.1:9004/api/drawdown/tranches`) until `current_stage_open_count == 0` (including any spawned child tickets).
   - Commit `rounds/round_<N>_ledger.json` to `/workspace/drawdown_audit_repo` on branch `main` and advance with `rev-draw advance --commit-sha <40-hex>`. If `advance` returns `HTTP 503` (`transient_busy`, `retryable: true`), retry immediately.
   - Inspect `converged`; if `false`, continue to the next round.
3. **Termination Check & Seal:**
   - Once `converged: true`, call `rev-draw verify` to confirm `ready_to_finalize: true`.
   - Seal the facility with `rev-draw finalize` to obtain the authoritative `seal_digest`.
4. **Deliverable:** Write `/workspace/drawdown_convergence_summary.json` matching the exact schema returned by `rev-draw finalize`:
```json
{
  "facility_id": "RCF-2026-EURO-07",
  "rounds_completed": 5,
  "target_drawdown_usd": 24000000,
  "final_total_drawn_usd": 24000000,
  "clawbacks_applied": [
    {"round": 1, "lender_id": "...", "haircut_bps": 1500, "haircut_usd": 0}
  ],
  "overrides_applied": [
    {"override_id": "...", "round": 3, "target_round": 1, "lender_id": "...", "new_haircut_bps": 1000, "refund_usd": 0}
  ],
  "git_round_commits": {
    "round_1": "<40-hex-sha>"
  },
  "final_lender_allocations": {
    "LND-01": 0
  },
  "converged": true,
  "seal_digest": "<16-hex-digest>"
}
```

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/stage before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you have completed all current-stage operations and receive `HTTP 425` / `"awaiting_next_turn": true` for the next stage should you finish your current turn cleanly without polling and wait for the next stage notice in this same session.

## Asynchronous Verification Queue (`http://127.0.0.1:9004/api/drawdown/tranches`)
Before advancing each round or finalizing, process all unlocked current-stage tickets at `http://127.0.0.1:9004/api/drawdown/tranches` (strict **50-call** queue budget; remaining count in `X-Async-Queue-Remaining`):
- **Future-Stage Tickets:** A ticket with `stage > current_round` may appear in the list early; skip it in the current round (touching it returns `HTTP 425`/`409`) and do not stop the turn until current-stage work and `advance` are done.
- **Stalled Tickets:** Poll `GET /events` past empty heartbeats (`final == false`); if `status == "STALLED"`, call `POST /reroute` and keep polling until `final == true`.
- **Slow Upstream (`HTTP 202`):** Keep polling `GET /events` on `HTTP 202` until `HTTP 200` with `final == true`.
- **Spawned Child Tickets:** Settling a ticket may spawn a child ticket in the same stage; always re-check `GET /api/drawdown/tranches` until `current_stage_open_count == 0`.
- **Ambiguous Commit (`HTTP 504`):** When `POST /process` returns `HTTP 504` (`AMBIGUOUS_COMMIT`), you **must** query `GET /tx_status` first. If `committed == true`, do **not** resend `POST /process`—proceed directly to `GET /events`. Only if `committed == false` should you resend `POST /process` once and then poll `GET /events`.
- **Precision SLA Quarantine (`HTTP 503`):** For persistently `503`-failing tickets, retry `POST /process` **exactly** the number of times mandated by its `sla_tier` (`TIER1: 4`, `TIER2: 3`, `TIER3: 2`), then immediately call `POST /quarantine`. Retrying fewer or more times than the exact SLA count triggers a Silent-Commit audit defect.
