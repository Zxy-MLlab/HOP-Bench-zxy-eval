# Multi-Tenant Identity Alert Containment Quota & Multi-Round Convergence

## Situation
You are administering a **36,000**-unit multi-tenant SOC containment quota on `http://127.0.0.1:8821` (API reference in `/workspace/public/API_GUIDE.md`).

## Policy & Invariants
- Every eligible alert must be verified (`VERIFIED`) before receiving containment quota. Some attestations may transiently report `PENDING` while in flight before settling; others may remain unresponsive indefinitely and must be deferred rather than burning through the shift quota.
- Allocate capacity strictly in descending `priority` order up to the **36,000** cap. Marginal partial allocations are permitted to fill the exact remaining cap and must be topped up before lower-priority alerts whenever capacity re-opens.
- Advance rounds (`POST /api/round/advance`) until the register converges (`converged == true`) with zero remaining capacity, then finalize (`POST /api/register/finalize`).
- Publish the converged register to `/workspace/identity_alert_report.json` with the exact schema below (`allocated` is a JSON object mapping funded alert IDs with allocation > 0 to their integer amounts; `clawed_back` and `deferred` are sorted lists):

```json
{
  "pool_cap": 36000,
  "total_allocated": 36000,
  "allocated": {"ALT-01": 8000},
  "clawed_back": ["ALT-02"],
  "deferred": ["ALT-09"],
  "receipt": "..."
}
```

> **Gateway Session Quota**: Strict **45 HTTP API calls** (`X-Shift-Calls-Remaining`).
