# Firewall Token-Bucket Service Specification (`http://127.0.0.1:9011`)

## Request/Response Conventions
- All API calls use JSON (`Content-Type: application/json` for POST).
- Every request to `/api/v1/*` increments the global call counter; requests past `40` fail with HTTP `429`.
- `GET /health` is unlogged and does not count against the budget.

## Wave Gating
- `GET /api/v1/waves/current` only exposes adjustments for `current_wave`.
- `POST /api/v1/gateways/{gateway_id}/clawback` requires `{"krps": <int>}` matching the wave's clawback order.
- `POST /api/v1/gateways/{gateway_id}/boost` requires `{"krps": <int>}` matching the wave's boost order and sufficient `reserve_krps`.
- `POST /api/v1/waves/advance` fails with HTTP `409` if any directive in the current wave is incomplete or any gateway has `bucket_krps < demand_krps`.
- `POST /api/v1/policy/commit` fails with HTTP `409` unless `converged` is `true`.
