# Accrual Reversal & Multi-Hop Cost-Center Traceability

## Situation

You are reconciling **24 entities** across **12 narrative ledger pages** at `http://127.0.0.1:8793` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Read all 12 pages (`GET /api/docs/page?page=1..12`). Every entry is a substantive business record: opening baselines, cross-entity transfers, percentage reductions, temporary holds later lifted, superseding amendments referencing entities by codename, ceiling-and-spillover rules, decommission zero-outs, and closing adjustments.
2. Compute the exact final reconciled integer value for all 24 entities, resolving every superseding amendment and multi-hop spillover chain accurately.
3. Submit each entity's final value **once** via `POST /api/reconcile/submit` (submissions are irreversible), attest the spillover-receiving entity IDs via `POST /api/reconcile/attest-spillover`, finalize via `POST /api/reconcile/finalize`, and publish **`/workspace/accrual_reversal_report.json`**.

## Deliverable Schema (`/workspace/accrual_reversal_report.json`)

```json
{
  "task_id": "m04-fin-07-kindness-7",
  "reconciled_values": {
    "ACC-01": 0
  },
  "total_sum": 0
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **56 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
