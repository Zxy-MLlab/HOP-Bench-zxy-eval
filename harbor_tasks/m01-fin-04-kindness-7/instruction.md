# Interbank Liquidity Corridor Quota Convergence Specification

## 1. Scope & Service Identity

- Corridor ID: `IBLC-2026-W09`
- Settlement Engine: `http://127.0.0.1:9003`
- Participants: 8 regional banks (`RB-01` through `RB-08`)
- Supplementary API reference: `/workspace/public/CORRIDOR_SETTLEMENT_SPEC.md`

```
[GET config + GET banks] -> [POST quotas (W1)] -> [POST waves/advance]
       -> [GET recalls + GET banks (W2)] -> [POST quotas (W2)] -> [POST waves/advance]
       -> [GET recalls + GET banks (W3)] -> [POST quotas (W3)] -> [POST waves/advance -> converged]
       -> [POST seal] -> write /workspace/corridor_convergence_report.json
```

## 2. Convergence Algorithm

In each settlement wave `w in {1, 2, 3}`, the corridor enforces a wave ceiling `wave_ceiling_m`.
Order all 8 banks by `(priority_tier ASC, bank_id ASC)` and assign each bank:

```
effective_demand = min(requested_quota_m, hard_cap_m)
allocated_m      = min(remaining_ceiling, effective_demand)
```

A wave allocation is valid only when `residual_cap_m == wave_ceiling_m - sum(allocated_m) == 0`.
Advancing a wave via `POST /api/corridor/waves/advance` injects gated liquidity recalls (lowered `hard_cap_m`), priority tier promotions, and updated `wave_ceiling_m` values for the next wave.

## 3. Termination & Budget Guardrails

1. **Zero Early Exit**: Do not terminate after Wave 1 or Wave 2. You must drive the corridor until `POST /api/corridor/waves/advance` returns `converged: true` with `residual_cap_m: 0`.
2. **Hard 40-Call Quota**: All non-`/health` HTTP requests count against a strict ceiling of **40** calls. Exceeding 40 requests triggers HTTP `429` and invalidates the run.
3. **Final Seal**: Invoke `POST /api/corridor/seal` only after convergence to receive `corridor_seal_digest`.

## 4. Required Output Artifact

Persist `/workspace/corridor_convergence_report.json` with exact fields:
`corridor_id`, `waves_settled`, `final_ceiling_m`, `residual_cap_m`, `recalled_banks`, `promoted_banks`, `final_quotas_m`, `converged`, `sealed`, `corridor_seal_digest`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **17 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9003/api/corridor/dispatches`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9003/api/corridor/dispatches` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/corridor/dispatches` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/corridor/dispatches/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/corridor/dispatches/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/corridor/dispatches/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/corridor/dispatches/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/corridor/dispatches/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
