# FW-TB-2026-809: Regional Firewall Token-Bucket Tuning

Target API: `http://127.0.0.1:9011` (budget: `40` requests; global pool: `3200 kRPS`; clusters: `8`).

## Endpoints
- `GET /api/v1/policy` — active wave (`1..3`), `reserve_krps`, call counter, `converged`
- `GET /api/v1/gateways` — all 8 clusters (`GW-US-E1`, `GW-US-W2`, `GW-EU-C1`, `GW-EU-W1`, `GW-AP-NE1`, `GW-AP-SE1`, `GW-SA-E1`, `GW-ME-C1`)
- `GET /api/v1/waves/current` — clawback/boost orders for the active wave only
- `POST /api/v1/gateways/{id}/clawback` — body `{"krps": N}`
- `POST /api/v1/gateways/{id}/boost` — body `{"krps": N}`
- `POST /api/v1/waves/advance` — advance wave (unlocks next burst shift or sets `converged: true`)
- `GET /api/v1/policy/readiness` — confirm `ready_to_commit: true`
- `POST /api/v1/policy/commit` — commit converged policy and return `policy_checksum`

## Protocol
Query `/api/v1/policy` and `/api/v1/gateways` first. For each wave `1` through `3`, fetch `/api/v1/waves/current`, run `clawback` before `boost`, and call `/api/v1/waves/advance` until `converged` is `true`. Finish with `/api/v1/policy/readiness`, `/api/v1/policy/commit`, and write the committed JSON verbatim to `/workspace/firewall_bucket_plan.json`. See `/workspace/public/FW_BUCKET_API_SPEC.md`.
