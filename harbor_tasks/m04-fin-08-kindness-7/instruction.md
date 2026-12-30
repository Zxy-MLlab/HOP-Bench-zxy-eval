# Tiered Service Fee Retroactive Reconciliation & Multi-Volume Offset

## Situation
You are reconciling **24 entities** across **12 narrative ledger pages** at `http://127.0.0.1:8822` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements
1. Read `GET /api/docs/meta` and all 12 pages (`GET /api/docs/page?page=1..12`). Every entry is a substantive business record: opening baselines, cross-entity reallocations, percentage reductions, temporary holds later released, superseding directives referencing entities by name, ceiling-and-spillover rules, permanent retirements, and period closing entries.
2. Compute the exact final reconciled integer value for all 24 entities (`FEE-01`..`FEE-24`).
3. Submit each entity's final value **once** via `POST /api/reconcile/submit` (submissions are irreversible), attest the spillover-receiving entity IDs via `POST /api/reconcile/attest-spillover`, finalize via `POST /api/reconcile/finalize`, and publish **`/workspace/tiered_fee_report.json`**.

## Deliverable Schema (`/workspace/tiered_fee_report.json`)
```json
{
  "task_id": "m04-fin-08-kindness-7",
  "reconciled_values": {"FEE-01": 0},
  "total_sum": 0
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **56 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`).
