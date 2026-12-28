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
  "allocated": {"WIRE-01": 0},
  "clawed_back": ["..."],
  "deferred": ["..."],
  "receipt": "..."
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **60 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`). Avoid blind retry storms.
