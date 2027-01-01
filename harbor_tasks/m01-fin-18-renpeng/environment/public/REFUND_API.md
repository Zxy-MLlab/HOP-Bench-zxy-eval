# Cross-Bank Refund Clearing CLI & HTTP API Reference

Official CLI: **`refund-desk`** (connects to `http://127.0.0.1:8792`).
- On `HTTP 200`, `refund-desk` prints JSON to stdout and exits `0`.
- On any non-200 response (`202`, `400`, `404`, `409`, `410`, `412`, `425`, `429`, `503`), `refund-desk` prints structured JSON `{"http_status": ..., "error": ..., "body": ...}` to **stderr** and exits **non-zero**.

## Read Commands
- `refund-desk health` -> `GET /health` (exempt from call quota)
- `refund-desk state` -> `GET /v1/state` (`stage`, `ledger_epoch`, `cycle_etag`, `provisional_balanced`, `converged`, `settled_final`, `claim_etags`)
- `refund-desk claims --cursor <N>` -> `GET /v1/claims?cursor=N` (archived `410 Gone` after Batch 1 commit)
- `refund-desk memos --stage <2..8>` -> `GET /v1/memos?stage=K` (`425` if gated; `410 Gone` after stage K advances)
- `refund-desk tx <tx_id>` -> `GET /v1/tx/{tx_id}` (`committed`, `receipt_id`)
- `refund-desk receipt <receipt_id>` -> `GET /v1/receipts/{receipt_id}/events` (poll until `final == true`)

## Mutating Commands (Require `--epoch <E> --etag <ETAG>`)
HTTP equivalents pass `X-Ledger-Epoch: <E>` and `If-Match: <ETAG>` headers.

- `refund-desk approve <id> --net <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/approve`
- `refund-desk freeze <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/freeze`
- `refund-desk commit-batch --epoch <E> --etag <CYCLE_ETAG>` -> `POST /v1/batches/commit`
- `refund-desk offset <id> --upheld <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/offset`
- `refund-desk adjust <id> --net <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/adjust`
- `refund-desk verify <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/verify`
- `refund-desk release <id> --net <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/release`
- `refund-desk arbitrate <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/arbitrate`
- `refund-desk reverse <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/reverse`
- `refund-desk audit-ack <id> --reason HIGH_VALUE_RECALL --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/audit_ack`
- `refund-desk recall <id> --amount <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/recall`
- `refund-desk recall-rebate <id> --amount <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/recall_rebate`
- `refund-desk clawback <id> --amount <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/clawback`
- `refund-desk hold-audit <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/hold_audit`
- `refund-desk reinstate <id> --amount <cents> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/reinstate`
- `refund-desk clear-audit <id> --epoch <E> --etag <CLAIM_ETAG>` -> `POST /v1/claims/{id}/clear_audit`
- `refund-desk advance --epoch <E> --etag <CYCLE_ETAG>` -> `POST /v1/settlement/advance`
- `refund-desk seal --epoch <E> --etag <CYCLE_ETAG>` -> `POST /v1/settlement/seal` (call once when `converged == true`)
