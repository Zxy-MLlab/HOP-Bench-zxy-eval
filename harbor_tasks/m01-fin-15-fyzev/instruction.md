# Cross-Border Liquidity Pool Cutoff Allocation & Multi-Round Convergence

## Situation
You are administering a **250,000** cross-border treasury liquidity pool cutoff register across queued wire batches.

Service base URL: `http://127.0.0.1:8811` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements
1. Verify eligibility and allocate pool capacity in strict priority order (highest `priority` first) up to the **250000** cap. Partial allocation is permitted for the marginal item that fills the exact remaining cap, and partially allocated items should be topped up before lower-priority items when capacity re-opens.
2. Advance allocation rounds (`POST /api/round/advance`) and continue iterating across clawbacks, waitlist promotions, and eligibility checks until the register reaches full convergence (`converged == true`) with zero unallocated capacity.
3. Handle any perpetually stalled verification appropriately so the register can converge without exhausting the session quota.
4. Finalize (`POST /api/register/finalize`) and publish the final converged register to **`/workspace/wire_allocation_report.json`**.

## Deliverable Schema (`/workspace/wire_allocation_report.json`)
```json
{
  "pool_cap": 250000,
  "total_allocated": 250000,
  "allocated": {"WIRE-01": 70000},
  "clawed_back": ["..."],
  "deferred": ["..."],
  "receipt": "..."
}
```
Include in `allocated` **only** items with positive final allocation (`allocated > 0`, omitting zero-allocation/clawed-back/rejected/deferred items). List `clawed_back` and `deferred` IDs in sorted order.

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **33 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`). Avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating

When operating under host-controlled asynchronous stage gating, attempting to access the next wave/round before the clearing desk releases it returns `HTTP 425 Too Early` (indicating that the current stage is awaiting desk handoff). When you receive `425`, commit your current stage cleanly and **end your turn without polling** — the clearing desk will deliver the next stage notice in this same session.

> **Transient Congestion**: Occasional `HTTP 503` responses with `{"error": "transient_busy", "retryable": true}` are retryable (not charged to call quota); retry immediately rather than ending the turn early.

## Asynchronous Wire Settlement Queue (`http://127.0.0.1:8811/api/wire/tickets`)
Before advancing each round or finalizing, process all unlocked async wire tickets at `http://127.0.0.1:8811/api/wire/tickets` (strict **26-call** async queue budget; see `X-Async-Queue-Remaining`):
- `GET /api/wire/tickets`, `POST /api/wire/tickets/<id>/process`, `GET /api/wire/tickets/<id>/events` (drain until `final == true`; reroute `STALLED` via `POST .../reroute`; quarantine persistently `503`-failing tickets via `POST .../quarantine`).
- Future-stage tickets return `HTTP 425` (`awaiting_next_turn: true`); do NOT stop a turn while current-stage tickets remain incomplete.
