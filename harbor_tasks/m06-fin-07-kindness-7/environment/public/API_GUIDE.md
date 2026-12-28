# Idempotent Clearing Correction 2PC Recovery & Orphan Reservation Abort — API Guide

Base URL: `http://127.0.0.1:8825`
Session call quota: **120 HTTP requests** (excluding `/health`).

## Endpoints
- `GET /api/bulletins` — Live fee/rate overrides (`fee_overrides_pct`).
- `GET /api/reservations` — List all reservations (including any orphan from prior shift).
- `GET /api/reservations/{res_id}` — Inspect a single reservation's live commit status.
- `GET /api/items/{item_id}` — Fetch live item state (`gross`, `fee_pct`, `rev`, `frozen`, `status`).
- `POST /api/items/{item_id}/hold` — Place a frozen item on hold.
- `POST /api/reservations` — Phase-1 reserve. Body: `{"item_id": "...", "fee_pct": <int>, "rev": <int>}`.
- `POST /api/reservations/{res_id}/commit` — Phase-2 commit.
- `POST /api/reservations/{res_id}/abort` — Abort an orphan or failed reservation.
- `POST /api/batch/finalize` — Finalize batch; returns `seal`.
