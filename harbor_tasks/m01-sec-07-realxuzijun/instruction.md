# Multi-Cluster Secret-Lease Revocation Runbook

Controller: `http://127.0.0.1:9013` | Docs: `/workspace/public/LEASE_REVOCATION_RUNBOOK.md` | Budget: **40** calls (excluding `/health`).

## Mission
Rotate Vault PKI root across **8 Kubernetes clusters** sharing **200** global revocation quota units. Stale sidecars re-mint leases across **3 gated rounds**; Round `N+1` stays locked until Round `N` finishes and advances.

## Procedure
1. Read `GET /api/lease/policy` and `GET /api/lease/clusters`.
2. Repeat for each unlocked round until `POST /api/lease/advance` returns `"converged": true`:
   - Poll `GET /api/lease/renewals`.
   - Quarantine **all** active-round renewals first (`POST /api/lease/quarantine-sidecar`).
   - Rebalance quota for each (`POST /api/lease/rebalance-quota`) from the cluster with maximum surplus (`revocation_quota - stale_leases`, tie-break lexicographical `cluster_id`).
   - Advance via `POST /api/lease/advance`.
3. Confirm `ready_to_seal: true` via `GET /api/lease/convergence-status`, then call `POST /api/lease/seal`.
4. Save the `/api/lease/seal` JSON response to `/workspace/lease_revocation_report.json`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9013/api/lease/revoke-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9013/api/lease/revoke-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/lease/revoke-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/lease/revoke-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/lease/revoke-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/lease/revoke-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/lease/revoke-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/lease/revoke-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
