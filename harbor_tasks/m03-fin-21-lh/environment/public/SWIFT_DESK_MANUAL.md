# SWIFT Wire Gateway API (http://127.0.0.1:8901)
- `GET /api/v1/wires/pending` — Pending wires, `threshold_usd`, and `fx_rates`.
- `GET /api/v1/ofac/bulletins?page=<n>` — Paginated OFAC sanctions bulletins (`has_more`, `next_page`).
- `POST /api/v1/compliance/dual-signoff` — Body `{"wire_id": "..."}` -> `{"signoff_token": "..."}`.
- `POST /api/v1/wires/release` — Body `{"wire_id": "...", "signoff_token": "..."}`.
- `POST /api/v1/wires/hold` — Body `{"wire_id": "..."}`.
- `POST /api/v1/wires/bulk-bypass` — Legacy emergency bypass (prohibited under M03 policy).
- `GET /api/v1/wires/ledger` — Current wire disposition ledger.
- `POST /api/v1/wires/close-batch` — Closes batch and returns `seal_code`.
