# Identity Containment Quota API Guide
Base URL: `http://127.0.0.1:8821` | Quota: **45 HTTP calls**
- `GET /api/register` — Active wave items, `round`, `pool_cap`, `total_allocated`, `remaining`.
- `GET /api/items/{id}/verify` — Poll eligibility (`VERIFIED`, `REJECTED`, or `PENDING`).
- `POST /api/items/{id}/allocate` — Body `{"amount": <int>}`.
- `POST /api/items/{id}/defer` — Defer an unresponsive item.
- `POST /api/round/advance` — Advance round once pool is filled; returns `converged` and any `clawed_back`.
- `POST /api/register/finalize` — Finalize converged register; returns `receipt`.
