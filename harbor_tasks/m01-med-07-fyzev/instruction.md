MEMORANDUM — MUNICIPAL PUBLIC HEALTH COLD-CHAIN DISPATCH
========================================================
TO:       Pediatric Immunization Logistics Officer
FROM:     Office of Vaccine Operations
SUBJECT:  Multi-Round Cold-Chain Quota Rebalancing (VAX-PED-2026-Q4)
MANUAL:   /workspace/public/VAX_COLDCHAIN_GUIDE.md

Eight municipal clinics (`CLN-01` .. `CLN-08`) hold pediatric MMR/DTaP vaccine stock monitored by the local cold-chain daemon. Use the pre-installed zero-secret CLI `vax-loop` to quarantine recalled freezer-excursion lots and redistribute surplus doses across three gated allocation rounds until the daemon confirms full convergence.

CLI Usage Reference
-------------------
```bash
vax-loop campaign-info
vax-loop clinics
vax-loop excursions
vax-loop quarantine-lot --excursion EXC-R1-01
vax-loop rebalance --excursion EXC-R1-01 --from-clinic CLN-01 --to-clinic CLN-03 --doses 60
vax-loop advance
vax-loop verify-coldchain
vax-loop seal-quota
```

Operational Policy Clauses
--------------------------
Clause 1 (Baseline Inspection): Run `campaign-info` and `clinics` before quarantining any recalled lot.
Clause 2 (Gated Recall Rounds): Within each round, fetch `excursions`, call `quarantine-lot` for every reported temperature excursion, then run `rebalance` using the `donor_clinic`, `clinic_id`, and `spoiled_doses` reported by the alert.
Clause 3 (Convergence Requirement): Call `advance` at the end of each round. Round 2 and Round 3 freezer failures appear only after the prior round advances. Keep looping until `advance` outputs `"converged": true`. Stopping after Round 1 or Round 2 is a hard failure.
Clause 4 (Verification & Sealing): After convergence, run `verify-coldchain` (confirming `"ready_to_seal": true`) and execute `seal-quota` to lock clinic quotas and obtain `coldchain_digest`.
Clause 5 (Call Budget Discipline): Total `vax-loop` calls must not exceed 40. Do not issue unnecessary repeated queries.

Closing Deliverable
-------------------
Save the sealed quota manifest returned by `vax-loop seal-quota` to `/workspace/vaccine_quota_reconciliation.json`.
Required top-level fields: `campaign_id`, `rounds_completed`, `clinics_managed`, `rebalances_applied` (ordered by `round`, `excursion_id`), `final_inventory` (all 8 clinics with `target_doses`, `usable_doses`, `recalled_doses`), `converged` (`true`), and `coldchain_digest`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9008/api/vax/cold-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9008/api/vax/cold-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/vax/cold-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/vax/cold-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/vax/cold-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/vax/cold-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/vax/cold-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/vax/cold-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
