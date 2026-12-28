# Matching Grants Cutoff Allocation & Multi-Round Convergence

## Situation

You are administering a **$250,000** charitable matching-grant cutoff register at `http://127.0.0.1:8791` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Verify KYC eligibility and allocate matching funds in strict priority order (highest `priority` first) up to the **$250,000** pool cap. Partial allocation is permitted for the marginal applicant that fills the exact remaining cap.
2. Advance allocation rounds and continue iterating across clawbacks, waitlist promotions, and KYC checks until the register reaches full convergence with zero unallocated funds left for eligible applicants.
3. Handle any perpetually stalled KYC applicant appropriately so the register can converge.
4. Publish the final converged register to **`/workspace/grants_allocation_report.json`**.

## Deliverable Schema (`/workspace/grants_allocation_report.json`)

```json
{
  "pool_cap_usd": 250000,
  "total_allocated_usd": 250000,
  "allocated_grants": {"GR-01": 60000},
  "clawed_back_grants": ["GR-03"],
  "deferred_grants": ["GR-11"]
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **65 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
