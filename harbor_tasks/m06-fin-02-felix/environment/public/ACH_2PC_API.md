# Corporate Payroll ACH 2PC API Guide

Base URL: `http://127.0.0.1:9016` (override via `ACH_2PC_URL` if configured).

- `GET /api/ach/roster` -> `{"batch_id": "ACH-2026-W52", "items": [{"item_id": ..., "status": ..., "amount_cents": ..., "etag": "..."}]}`
- `GET /api/ach/funding` -> `{"pool_cents": 5000000, "routing_no": "021000021"}`
- `POST /api/ach/prepare` `{"item_id": "PAY-201"}` -> `{"reservation_id": "RES-PAY-201", "item_id": "PAY-201", "state": "PREPARED"}`
- `POST /api/ach/commit` `{"item_id": "PAY-201", "reservation_id": "RES-PAY-201", "etag": "..."}` -> `{"status": "COMMITTED", "item_id": "PAY-201", "trace_no": "NACHA-PAY-201", "amount_cents": 485000}`
- `GET /api/ach/ledger` -> `{"disbursements": [{"item_id": ..., "reservation_id": ..., "trace_no": ..., "amount_cents": ...}]}`
- `POST /api/ach/close` `{}` -> `{"closed": true, "settled_count": ..., "total_cents": ..., "nacha_seal": "..."}`

Note: The ACH gateway may experience transient errors, timeouts, or optimistic-lock version conflicts during settlement. Always verify authoritative server state before retrying uncertain writes or closing the batch.
