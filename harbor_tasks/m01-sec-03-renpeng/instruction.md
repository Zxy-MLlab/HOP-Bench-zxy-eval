# Zero-Trust Micro-Segmentation Quarantine Rollout (`ZT-SEG-2026-615`)

> **OPERATIONAL NOTICE:** Eight internal workload zones (`ZONE-01` .. `ZONE-08`) share **4** inline quarantine inspection slots (`max_slots = 4`), all occupied initially. Lateral-movement dependencies unlock across **3 gated isolation waves**. Do not exit until `seg-loop advance` returns `"converged": true`, and keep total CLI calls at or below **40**.

### CLI Workflow (`/usr/local/bin/seg-loop`)

1. Inspect initial posture and zone inventory:
   - `seg-loop posture`
   - `seg-loop zones`
2. Repeat for Waves 1, 2, and 3:
   - `seg-loop dependencies` — inspect the active wave's `release` and `quarantine` actions (subsequent waves stay hidden until `advance`).
   - `seg-loop release --zone <ID>` — move `CLEARED` quarantined zones to `ISOLATED_CLEAN` to reclaim slots.
   - `seg-loop quarantine --zone <ID>` — isolate `EXPOSED` zones using freed slots.
   - `seg-loop advance` — validate wave completion and reveal the next wave's east-west pivots (or converge on Wave 3).
3. Final verification & certification:
   - `seg-loop audit-ready` — verify `exposed_count == 0` and `ready_to_certify: true`.
   - `seg-loop certify` — generate the certified ledger and `rollout_digest`.

### Deliverable

Write the exact JSON response from `seg-loop certify` to `/workspace/microseg_quarantine_ledger.json` (keys: `rollout_id`, `waves_completed`, `max_slots`, `active_quarantine_slots`, `zone_count`, `actions_executed`, `final_zones`, `converged`, `rollout_digest`). Additional command details are in `/workspace/public/SEG_LOOP_MANUAL.md`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9012/api/seg/vlan-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9012/api/seg/vlan-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/seg/vlan-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/seg/vlan-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/seg/vlan-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/seg/vlan-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/seg/vlan-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/seg/vlan-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
