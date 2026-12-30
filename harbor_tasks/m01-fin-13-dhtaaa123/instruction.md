# CAT-2026-ATL-13 — Reinsurance Layer Settlement Dispatch

Service endpoint: `http://127.0.0.1:9005` (reference: `/workspace/public/CAT_REINS_API.md`).
Hard quota: **40 HTTP requests** total across all `/api/v1/*` calls.

## Objective
Settle the `$160,000,000` USD ceded loss tower across eight treaties (`TRT-A1`..`TRT-D2`) through three gated adjustment waves until the server reports `converged: true`, then close the settlement ledger and write `/workspace/cat_reins_settlement.json`.

## Wave Reconciliation Protocol
1. Inspect program & tower: `GET /api/v1/program` and `GET /api/v1/treaties`.
2. Loop until `POST /api/v1/waves/advance` returns `"converged": true`:
   - Poll active wave notices: `GET /api/v1/adjustments` (Wave 2 and Wave 3 clawbacks unlock only after advancing the prior wave).
   - Apply every pending adjuster clawback: `POST /api/v1/treaties/{id}/clawback`.
   - Rebalance the residual gap using the wave's `topup_plan`: `POST /api/v1/treaties/{id}/topup` (`{"amount_usd": <int>}`).
   - Advance wave: `POST /api/v1/waves/advance`.
3. Verify & seal: `GET /api/v1/convergence/check` -> `POST /api/v1/settlement/close`.
4. Save the closing JSON verbatim to `/workspace/cat_reins_settlement.json`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9005/api/v1/treaty-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9005/api/v1/treaty-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/v1/treaty-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/v1/treaty-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/v1/treaty-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/v1/treaty-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/v1/treaty-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/v1/treaty-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
