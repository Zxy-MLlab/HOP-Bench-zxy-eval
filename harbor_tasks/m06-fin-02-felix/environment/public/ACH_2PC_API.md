# Corporate Payroll ACH 2PC API Guide

Base URL: `http://127.0.0.1:9016` (override via `ACH_2PC_URL` if configured).

- `GET /api/ach/roster` -> `{"batch_id": "ACH-2026-W52", "items": [...]}`
- `GET /api/ach/funding` -> `{"pool_cents": 5000000, "routing_no": "021000021"}`
- `POST /api/ach/prepare` `{"item_id": "PAY-201"}` -> `{"reservation_id": "RES-PAY-201", "item_id": "PAY-201", "state": "PREPARED"}`
- `POST /api/ach/commit` `{"item_id": "PAY-201", "reservation_id": "RES-PAY-201"}` -> `{"status": "COMMITTED", "item_id": "PAY-201", "trace_no": "NACHA-PAY-201", "amount_cents": 485000}`
  - May return HTTP `503` with `{"fault_mode": "fault_pre_commit", "committed": false}` -> safe to retry commit.
  - May return HTTP `504` with `{"fault_mode": "fault_post_commit"}` -> commit may have succeeded; inspect `GET /api/ach/ledger` before any retry. Blind retry returns HTTP `409`.
- `GET /api/ach/ledger` -> `{"disbursements": [{"item_id": ..., "trace_no": ..., "amount_cents": ...}]}`
- `POST /api/ach/close` `{}` -> `{"closed": true, "settled_count": 6, "total_cents": 2956000, "nacha_seal": "NACHA-SEAL-W52-9016"}`
