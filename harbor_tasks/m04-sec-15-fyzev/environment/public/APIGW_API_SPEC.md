# API-Gateway Rate-Anomaly HTTP Service (`http://127.0.0.1:9055`)

- `GET /api/apigw/gateways` — returns the 8 baseline edge gateways (`gateway_id`, `pop_region`, `burst_incidents`, `severity_weight`, `bypass_tokens`).
- `GET /api/apigw/thresholds` — returns `bypass_penalty` and ordered `quarters` (`Q1..Q4`).
- `GET /api/apigw/quarter/<Q1|Q2|Q3|Q4>` — streams quarterly gateway telemetry with one embedded `RATE_ANOMALY_DIRECTIVE`.
- `POST /api/apigw/checkpoint/<Q1|Q2|Q3|Q4>` — persists the extracted `directive_id` to SQLite (`{"directive_id": "..."}`).
- `POST /api/apigw/reconcile` — records reconciled gateway sets and total anomaly score (`{"active_gateways": [...], "retired_gateways": [...], "total_anomaly_score": <int>}`).
- `POST /api/apigw/finalize` — seals the ledger (`{"total_anomaly_score": <int>}`) and returns `ledger_seal`.
