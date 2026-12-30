# Cross-Border Liquidity Pool Cutoff Allocation — API Guide

Base URL: `http://127.0.0.1:8811`. Session call quota: **96 HTTP requests** (excluding `/health`).

## Endpoints
- `GET /api/register` — Current `round`, `pool_cap`, `total_allocated`, `remaining`, `corridors` (`cap`, `allocated`, `remaining`), and visible `items` (`verify_tier`, `clawback_pending`, etc.).
- `GET /api/items/{item_id}/verify` — Run eligibility verification (`200 VERIFIED`, `200 REJECTED`, `202 AML_SCREENING`, or `200 PENDING`).
- `GET /api/items/{item_id}/tx_status` — Check commit outcome after `202 AMBIGUOUS_TRANSFER` (`committed`, `allocated_total`).
- `POST /api/items/{item_id}/clawback` — Reclaim a `clawback_pending == 1` item back into the pool/corridor.
- `POST /api/items/{item_id}/allocate` — Body: `{"amount": <int>}`. Adds `amount` to a verified item's allocation; may return `200` or `202 AMBIGUOUS_TRANSFER`.
- `POST /api/items/{item_id}/release_capacity` — Body: `{"amount": <int>}`. Releases allocated capacity back to the corridor and global pool.
- `POST /api/items/{item_id}/defer` — Defer a permanently `PENDING` item after exact `verify_tier` check count (`STANDARD: 3`, `FAST_TRACK: 2`).
- `POST /api/round/advance` — Snapshot current round silently and advance until `converged == true`.
- `POST /api/register/finalize` — Finalize register silently; returns `receipt`.
