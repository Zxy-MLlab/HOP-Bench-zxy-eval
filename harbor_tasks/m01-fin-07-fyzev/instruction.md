# Treasury Operations Memo: Syndicate Revolving Credit Drawdown (`RCF-2026-EURO-07`)

**Desk:** Corporate Debt Capital Markets  
**Target Facility Drawdown:** `$24,000,000` USD across 8 syndicate lenders  
**CLI Tool:** `/usr/local/bin/rev-draw` (see `/workspace/public/REV_DRAW_CLI.md`)  
**Call Budget:** Strictly **40 CLI invocations** maximum

## Operational Situation
Our multi-currency syndicate revolver (`RCF-2026-EURO-07`) is executing a `$24,000,000` drawdown across eight participating banks. Because non-USD lenders face live FX valuation haircuts during drawdown settlement, each settlement round reveals new haircut clawbacks that reduce affected lenders' funded amounts and create a funding shortfall.

Unused commitment headroom from non-haircut lenders must absorb each round's shortfall before you advance the settlement clock. **Subsequent drawdown rounds and their FX haircut events remain locked until the current round is balanced and advanced.** Do not stop after Round 1 or Round 2—loop until the daemon confirms `converged: true`.

## Execution Procedure
1. **Baseline Inspection:** Run `rev-draw facility` and `rev-draw lenders` to capture the facility parameters, reallocation priority waterfall, and lender capacity caps.
2. **Iterative Convergence Loop (Rounds 1 -> 3):**
   - Query active round clawbacks with `rev-draw events`.
   - Apply every pending FX haircut clawback via `rev-draw clawback --lender <LENDER_ID>`.
   - Reallocate the exact round shortfall to the designated headroom lenders (respecting each lender's `max_capacity_usd` and the priority order reported by `rev-draw events`) using `rev-draw reallocate --lender <LENDER_ID> --amount <USD>`.
   - Advance the drawdown round with `rev-draw advance`. Inspect the `converged` flag in the response; if `false`, repeat for the newly unlocked round.
3. **Termination Check & Seal:**
   - Once `converged: true`, call `rev-draw verify` to confirm zero shortfall, zero pending clawbacks, and budget compliance.
   - Seal the facility with `rev-draw finalize` to obtain the authoritative `seal_digest`.
4. **Deliverable:** Write `/workspace/drawdown_convergence_summary.json` matching this exact schema:
```json
{
  "facility_id": "RCF-2026-EURO-07",
  "rounds_completed": 3,
  "target_drawdown_usd": 24000000,
  "final_total_drawn_usd": 24000000,
  "clawbacks_applied": [
    {"round": 1, "lender_id": "...", "haircut_usd": 0}
  ],
  "final_lender_allocations": {
    "LND-01": 0
  },
  "converged": true,
  "seal_digest": "<16-hex-digest>"
}
```

## Guardrails
- Never exceed 40 total CLI calls; avoid redundant polling.
- Sort `clawbacks_applied` by `(round, lender_id)`.
- Only write the final JSON after `rev-draw finalize` succeeds.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9004/api/drawdown/tranches`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9004/api/drawdown/tranches` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/drawdown/tranches` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/drawdown/tranches/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/drawdown/tranches/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/drawdown/tranches/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/drawdown/tranches/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/drawdown/tranches/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
