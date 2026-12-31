# Trade-Finance LC 2PC Settlement API (`http://127.0.0.1:9020`)

All requests and responses use JSON (`Content-Type: application/json`).

## Endpoints
- `GET /health` — Service liveness probe.
- `GET /api/lc/drafts` — Returns facility ID and LC drawdown drafts (`draft_id`, `exporter`, `amount_cents`, `compliance_status`, `discrepancy_note`, `version`, `etag`).
- `GET /api/lc/credit-line` — Returns `facility_id`, `credit_limit_cents`, and `issuing_bic`.
- `POST /api/lc/stage` — Body: `{"draft_id": "LC-4101"}`. Phase 1 collateral hold.
- `POST /api/lc/settle` — Body: `{"draft_id": "LC-4101", "version": 1}` (or `"etag": "..."`). Phase 2 SWIFT MT700 settlement; returns `draft_id`, `swift_ref`, `amount_cents`.
- `GET /api/lc/settled-ledger` — Returns `{"settled": [...]}` with committed `draft_id`, `swift_ref`, and `amount_cents` records.
- `POST /api/lc/seal-batch` — Body: `{}`. Finalizes settlement batch and returns `ucp600_seal`, `settled_count`, `settled_drafts`, and `total_settled_cents`.

Note: The settlement gateway may experience transient errors, timeouts, or optimistic-lock version conflicts. Always verify authoritative server state before retrying uncertain writes or sealing the batch.
