# Chargeback Refund 2PC Engine Spec

Base URL: `http://127.0.0.1:9018` (override via `CBK_2PC_URL`).

- `GET /api/cbk/cases` -> `{"cases": [...]}` (8 chargeback cases; status `APPROVED` or `DISPUTED`)
- `GET /api/cbk/reserve` -> `{"acquirer_bin": "441908", "reserve_cents": 1000000}`
- `POST /api/cbk/hold` `{"case_id": "CBK-701"}` -> `{"case_id": "CBK-701", "hold_token": "HLD-CBK-701", "status": "HELD"}`
- `POST /api/cbk/refund` `{"case_id": "CBK-701", "hold_token": "HLD-CBK-701"}` -> `{"status": "REFUNDED", "case_id": "CBK-701", "arn_code": "ARN-CBK-701", "refund_cents": 14950}`
  - HTTP `503` (`fault_pre_commit`): not persisted; retry refund.
  - HTTP `504` (`fault_post_commit`): already persisted; reconcile via `GET /api/cbk/refunds` (blind retry -> HTTP `409`).
- `GET /api/cbk/refunds` -> `{"refunds": [{"case_id": ..., "arn_code": ..., "refund_cents": ...}]}`
- `POST /api/cbk/seal` `{}` -> `{"sealed": true, "refund_count": 6, "total_refund_cents": 201500, "network_digest": "CBK-NET-DIGEST-9018"}`
