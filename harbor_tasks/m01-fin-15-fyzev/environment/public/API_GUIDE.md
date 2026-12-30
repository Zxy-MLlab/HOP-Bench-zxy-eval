# Cross-Border Liquidity Pool Cutoff Allocation & Multi-Round Convergence — API Guide

Base URL: `http://127.0.0.1:8811`
Session call quota: **33 HTTP requests** (excluding `/health`).

## Endpoints
- `GET /api/register` — Current round, `pool_cap`, `total_allocated`, `remaining`, and visible `items` (sorted by priority descending).
- `GET /api/items/{item_id}/verify` — Run eligibility verification (`VERIFIED`, `REJECTED`, or `PENDING`).
- `POST /api/items/{item_id}/allocate` — Body: `{"amount": <int>}`. Adds `amount` to the verified item's allocation.
- `POST /api/items/{item_id}/defer` — Defer a stalled item so lower-priority items can proceed.
- `POST /api/round/advance` — Advance round once pool is filled; returns `converged` and any `clawed_back` items.
- `POST /api/register/finalize` — Finalize converged register; returns `receipt`.
