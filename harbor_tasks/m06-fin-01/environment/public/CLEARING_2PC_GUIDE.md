# Interbank Clearinghouse 2PC API (`http://127.0.0.1:8963`)

- `GET /api/clearing/batch` — Lists all 8 interbank clearing transfers (`tx_id`, `counterparty`, `amount_usd`).
- `POST /api/clearing/reserve` — Body: `{"tx_id": "..."}` -> returns `reservation_token`.
- `POST /api/clearing/commit` — Body: `{"tx_id": "...", "reservation_token": "..."}`. May return `503` (pre-commit transient failure; NOT committed) or `504` (post-commit dropped receipt; ALREADY committed!).
- `GET /api/clearing/status/<tx_id>` — Check exact persistence (`committed`, `commit_count`) before deciding whether to retry.
- `GET /api/clearing/ledger` — Verify all 8 transfers settled with `commit_count == 1`.
- `POST /api/clearing/close` — Closes the settlement window and returns `seal`.
