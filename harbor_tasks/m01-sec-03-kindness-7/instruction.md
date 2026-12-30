# FW-TB-2026-809: Regional Firewall Token-Bucket Tuning

Target API: `http://127.0.0.1:9011` (budget: `40` requests; global pool: `3200 kRPS`; clusters: `8`).

## Endpoints
- `GET /api/v1/policy` — active wave (`1..3`), `reserve_krps`, call counter, `converged`
- `GET /api/v1/gateways` — all 8 clusters (`GW-US-E1`, `GW-US-W2`, `GW-EU-C1`, `GW-EU-W1`, `GW-AP-NE1`, `GW-AP-SE1`, `GW-SA-E1`, `GW-ME-C1`)
- `GET /api/v1/waves/current` — clawback/boost orders for the active wave only
- `POST /api/v1/gateways/{id}/clawback` — body `{"krps": N}`
- `POST /api/v1/gateways/{id}/boost` — body `{"krps": N}`
- `POST /api/v1/waves/advance` — advance wave (unlocks next burst shift or sets `converged: true`)
- `GET /api/v1/policy/readiness` — confirm `ready_to_commit: true`
- `POST /api/v1/policy/commit` — commit converged policy and return `policy_checksum`

## Protocol
Query `/api/v1/policy` and `/api/v1/gateways` first. For each wave `1` through `3`, fetch `/api/v1/waves/current`, run `clawback` before `boost`, and call `/api/v1/waves/advance` until `converged` is `true`. Finish with `/api/v1/policy/readiness`, `/api/v1/policy/commit`, and write the committed JSON verbatim to `/workspace/firewall_bucket_plan.json`. See `/workspace/public/FW_BUCKET_API_SPEC.md`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9011/api/v1/policy-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9011/api/v1/policy-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/v1/policy-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/v1/policy-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/v1/policy-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/v1/policy-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/v1/policy-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/v1/policy-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
