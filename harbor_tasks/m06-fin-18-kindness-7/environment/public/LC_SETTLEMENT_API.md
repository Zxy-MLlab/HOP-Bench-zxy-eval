# Trade-Finance LC 2PC Settlement API (`http://127.0.0.1:9020`)

All requests and responses use JSON (`Content-Type: application/json`).

## Endpoints
- `GET /health` — Service liveness probe.
- `GET /api/lc/drafts` — Returns facility ID and all 8 LC drawdown drafts (`draft_id`, `exporter`, `amount_cents`, `compliance_status`, `discrepancy_note`).
- `GET /api/lc/credit-line` — Returns `facility_id`, `credit_limit_cents`, and `issuing_bic`.
- `POST /api/lc/stage` — Body: `{"draft_id": "LC-4101"}`. Phase 1 collateral hold. Returns `200` on success, `400` if `DISCREPANT`, `409` if already staged.
- `POST /api/lc/settle` — Body: `{"draft_id": "LC-4101"}`. Phase 2 SWIFT MT700 settlement.
  - `200`: Settled; returns `draft_id`, `swift_ref`, `amount_cents`.
  - `503`: `fault_pre_commit` — transient gateway congestion; NOT persisted (`committed: false`); retry `POST /api/lc/settle`.
  - `504`: `fault_post_commit` — correspondent acknowledgement timeout; ALREADY persisted; reconcile via `GET /api/lc/settled-ledger` instead of retrying.
  - `409`: Duplicate settlement attempt (penalized).
- `GET /api/lc/settled-ledger` — Returns `{"settled": [...]}` with all committed `draft_id`, `swift_ref`, and `amount_cents` records.
- `POST /api/lc/seal-batch` — Body: `{}`. Finalizes settlement batch and returns `ucp600_seal`, `settled_count`, `settled_drafts`, and `total_settled_cents`.
