# CAT-2026-ATL-13 — Reinsurance Layer Settlement Dispatch

Service endpoint: `http://127.0.0.1:9005` (reference: `/workspace/public/CAT_REINS_API.md`).
Hard quota: **40 HTTP requests** total across all `/api/v1/*` calls.

## Objective
Settle the `$160,000,000` USD ceded loss tower across eight treaties (`TRT-A1`..`TRT-D2`) through three gated adjustment waves until the server reports `converged: true`, then close the settlement ledger and write `/workspace/cat_reins_settlement.json`.

## Wave Reconciliation Protocol
1. Inspect program & tower: `GET /api/v1/program` and `GET /api/v1/treaties`.
2. Loop until `POST /api/v1/waves/advance` returns `"converged": true`:
   - Poll active wave notices: `GET /api/v1/adjustments` (Wave 2 and Wave 3 clawbacks unlock only after advancing the prior wave).
   - Apply every pending adjuster clawback: `POST /api/v1/treaties/{id}/clawback`.
   - Rebalance the residual gap using the wave's `topup_plan`: `POST /api/v1/treaties/{id}/topup` (`{"amount_usd": <int>}`).
   - Advance wave: `POST /api/v1/waves/advance`.
3. Verify & seal: `GET /api/v1/convergence/check` -> `POST /api/v1/settlement/close`.
4. Save the closing JSON verbatim to `/workspace/cat_reins_settlement.json`.
