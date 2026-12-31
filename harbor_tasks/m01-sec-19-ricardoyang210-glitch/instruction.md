---
rfc: SEC-REL-2026-19
service: http://127.0.0.1:9015
scope: 8 microservice repositories, 3 gated CI build waves
budget_limit: 40 HTTP requests (excluding /health)
artifact: /workspace/dep_patch_convergence.json
---

## Supply-Chain Dependency Patch-Wave Specification

An upstream OpenSSL/gRPC transitive vulnerability cascade affects our microservice fleet. The local release orchestrator (`http://127.0.0.1:9015`) tracks **80 shared CI runner slots** across **8 microservice repositories**. Advancing a build wave exposes newly discovered transitive CVE regressions that require lockfile pinning and CI runner reallocation before the next wave can unlock.

Full HTTP contract details live in `/workspace/public/DEP_PATCH_SPEC.md`.

### Wave Progression & Allocation Invariants

| Invariant | Requirement |
| --- | --- |
| Initialization | Query `GET /api/dep/manifest` and `GET /api/dep/repos` before mutating any repository. |
| Wave Locking | Wave `k+1` regressions remain hidden until Wave `k` is resolved and `POST /api/dep/advance-wave` succeeds. |
| Two-Phase Mutation | Within each wave, inspect `GET /api/dep/regressions`, pin **all** active advisories via `POST /api/dep/pin-patch`, then reallocate CI runners for each via `POST /api/dep/reallocate-runners`. |
| Donor Policy | Select the donor repository with maximum idle surplus (`runner_slots - required_slots`); break ties by alphabetically smallest `repo_id`. |
| Termination Gate | Loop `POST /api/dep/advance-wave` until `"converged": true`. Then call `GET /api/dep/convergence-gate` (confirming `"ready_to_release": true`) before calling `POST /api/dep/release-wave`. |
| Call Cap | Stay at or below **40** total API calls; avoid duplicate GET/POST probes. |

### Required Deliverable Schema (`/workspace/dep_patch_convergence.json`)
Write the exact JSON payload returned by `POST /api/dep/release-wave`:
`release_id`, `waves_completed`, `total_runner_slots`, `reallocations_executed`, `final_repos`, `converged`, and `release_digest`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9015/api/dep/attest-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9015/api/dep/attest-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/dep/attest-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/dep/attest-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/dep/attest-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/dep/attest-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/dep/attest-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/dep/attest-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
