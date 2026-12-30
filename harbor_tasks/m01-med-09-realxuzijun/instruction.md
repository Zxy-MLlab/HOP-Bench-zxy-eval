# Protocol ONC-PH3-2026-09 — Accrual Screening Convergence

Target service: `http://127.0.0.1:9009` (docs: `/workspace/public/TRIAL_ENROLLMENT_MANUAL.md`).

```yaml
protocol: ONC-PH3-2026-09
cohorts: [COH-01, COH-02, COH-03, COH-04, COH-05, COH-06, COH-07, COH-08]
target_accrual: 48
gated_rounds: 3
max_http_calls: 40
deliverable: /workspace/trial_enrollment_convergence.json
```

## Phase A — Initialize
Query `GET /api/trial/protocol` and `GET /api/trial/cohorts` before mutating cohort state.

## Phase B — Biomarker Cascade Cycle
Iterate until `POST /api/trial/advance-round` emits `"converged": true`:
1. `GET /api/trial/screen-fails`
2. `POST /api/trial/record-screen-fail` (`{"fail_id": "..."}`)
3. `POST /api/trial/cascade-slot` (`{"fail_id": "...", "to_cohort": "<standby_target>"}`)
4. `POST /api/trial/advance-round` (`{}`)

New central-lab exclusions unlock strictly upon round advancement; early exit prior to convergence invalidates the solution.

## Phase C — Freeze & Export
1. Verify `"ready_to_lock": true` via `GET /api/trial/convergence-check`.
2. Seal accrual via `POST /api/trial/lock-enrollment` (`{}`).
3. Save the exact JSON response (`protocol_id`, `rounds_completed`, `total_slots`, `cascades_executed`, `final_cohorts`, `converged`, `enrollment_digest`) to `/workspace/trial_enrollment_convergence.json`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9009/api/trial/irb-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9009/api/trial/irb-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/trial/irb-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/trial/irb-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/trial/irb-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/trial/irb-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/trial/irb-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/trial/irb-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
