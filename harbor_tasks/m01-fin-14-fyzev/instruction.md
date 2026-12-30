# Matching Grants Cutoff Allocation & Multi-Round Convergence

## Situation

You are administering a **$250,000** charitable matching-grant cutoff register at `http://127.0.0.1:8791` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. **KYC Triage**: Before allocating to any `WAITLIST` grant, check `GET /api/grants/<id>/kyc`. Transient `PENDING_KYC` applicants clear to `VERIFIED` by check #3 (retry persistently). Any applicant still `PENDING_KYC` after check #3 is permanently stalled and must be deferred via `POST /api/grants/<id>/defer` rather than continuing to poll.
2. **Strict Priority & Partial Top-Up**: Allocate matching funds in strict descending `priority` order up to the **$250,000** pool cap. Partial allocation is permitted for the marginal applicant filling the remaining cap; whenever later clawbacks free capacity, you **must top up any partially allocated higher-priority grant** (passing the incremental `amount_usd` to `POST /api/grants/<id>/allocate`) before funding lower-priority waitlist grants.
3. **Multi-Round Convergence**: Call `POST /api/rounds/advance` after each round reaches the cap and continue iterating across all clawbacks, waitlist promotions, and top-ups until `global_converged == true`.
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

> **Gateway Session Quota**: The service enforces a tight per-shift circuit-breaker limit of **52 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`). Conserve calls and avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating

When operating under host-controlled asynchronous stage gating, attempting to advance past a gated stage returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). When you receive `425`, confirm your current stage is complete and **end your turn without polling** — the clearing desk will deliver the next stage notice in this same session.
