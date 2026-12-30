# COMMODITY FUTURES MARGIN-POOL REBALANCING RUNBOOK (`CMX-POOL-2026-Q4`)

## SYSTEM INTERFACE: `/usr/local/bin/fut-rebal`

Operate the clearing-house margin pool strictly through the `fut-rebal` CLI (additional examples in `/workspace/public/MARGIN_CLI_REFERENCE.md`). Eight clearing members participate across 3 gated rebalancing rounds:
- `CM-11` (Ironclad Commodities Clearing)
- `CM-12` (Valkyrie Energy Futures)
- `CM-13` (Meridian Metals Desk)
- `CM-14` (Boreal Agri Derivatives)
- `CM-15` (Caspian Crude Clearing)
- `CM-16` (Pampas Grain Exchange)
- `CM-17` (Copperbelt Futures Corp)
- `CM-18` (Pacific LNG Clearing)

### COMMAND REFERENCE

| Invocation | Operation | Notes |
| :--- | :--- | :--- |
| `fut-rebal rules` | Query pool parameters | Returns 50% ratio rule, `max_rounds = 3`, `call_budget = 40` |
| `fut-rebal pool` | Inspect member ledger | Shows `gross_exposure_k`, `posted_margin_k`, `stale_flag`, `status` |
| `fut-rebal disqualify <MEMBER_ID>` | Remove stale member | Required whenever an active member has `stale_flag == 1` |
| `fut-rebal call-margin --round <N> --calls-json '<MAP>'` | Post top-up calls | Map each under-margined active member to `gross_exposure_k // 2 - posted_margin_k` |
| `fut-rebal advance` | Gate to next round | Unlocks Round 2 & Round 3 variation-margin shocks + stale flags; sets `converged: true` after Round 3 |
| `fut-rebal close` | Seal converged pool | Rejected with exit status 1 until `converged` is `true` |

### EXECUTION PROTOCOL

```bash
# Phase 0: Baseline discovery
fut-rebal rules
fut-rebal pool

# Phase 1..3: Repeat until `fut-rebal advance` returns `"converged": true`
#   1) Disqualify any ACTIVE member where stale_flag == 1
#   2) Compute deficit_k = max(0, gross_exposure_k // 2 - posted_margin_k)
#   3) Submit non-zero deficits via `fut-rebal call-margin --round <N> --calls-json '{...}'`
#   4) Run `fut-rebal advance` and inspect `"converged"`

# Phase 4: Final seal
fut-rebal close
```

### TERMINATION & BUDGET INVARIANTS

- **NO EARLY EXIT**: Rounds 2 and 3 introduce late variation-margin outflows, exposure spikes, and stale-bid flags that remain hidden until `fut-rebal advance` executes. Stopping before `converged: true` fails verification.
- **40-CALL CEILING**: Every `fut-rebal` command consumes 1 daemon call. Exceeding 17 calls triggers HTTP 429 and fails the task.
- **FINAL ARTIFACT**: Save `/workspace/futures_margin_rebalance.json` matching the `fut-rebal close` payload:

```json
{
  "pool_id": "CMX-POOL-2026-Q4",
  "rounds_executed": 3,
  "active_members": ["CM-11", "..."],
  "disqualified_members": ["..."],
  "total_margin_called_k": 0,
  "final_active_posted_k": 0,
  "converged": true,
  "closed": true,
  "rebalance_checksum": "<16-char hex>"
}
```

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **17 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9002/api/rebal/vouchers`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9002/api/rebal/vouchers` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/rebal/vouchers` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/rebal/vouchers/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/rebal/vouchers/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/rebal/vouchers/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/rebal/vouchers/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/rebal/vouchers/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
