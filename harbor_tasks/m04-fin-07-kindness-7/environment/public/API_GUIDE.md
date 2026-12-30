# Accrual Reversal & Multi-Hop Cost-Center Traceability REST API

Base URL: `http://127.0.0.1:8793` (`$ACCRUAL_URL`). JSON payloads.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/docs/meta` | — | Binder metadata (`total_pages`, `entity_ids`). |
| `GET /api/docs/page` | `page=1..12` | Fetch narrative ledger page (`page`, `entries`: list of plain-text records). |
| `POST /api/reconcile/submit` | `{"entity_id":str,"final_value":int}` | Persist reconciled final integer value for one entity (irreversible once submitted). |
| `POST /api/reconcile/attest-spillover` | `{"spillover_ids":[...]}` | Attest the spillover-receiving entity IDs before finalizing. |
| `POST /api/reconcile/finalize` | `{}` | Finalize reconciliation cycle. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **56 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
