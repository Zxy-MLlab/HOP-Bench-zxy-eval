# SIEM Streaming Audit API (`http://127.0.0.1:9049`)

- `GET /api/siem/policy` — returns `suppression_cap`, `excess_penalty`, and `quarters`.
- `GET /api/siem/tenants` — returns the 8 baseline SIEM tenant records (`tenant_id`, `cluster`, `suppressed_rules`, `rule_weight`).
- `GET /api/siem/quarter/<Q1|Q2|Q3|Q4>` — streams quarterly SIEM alert-suppression telemetry containing one embedded `BINDING_SUPPRESSION_DIRECTIVE` per quarter. Read `Q1` before `Q2` and `Q3` before `Q4`.
- `POST /api/siem/checkpoint/H1` — records the H1 (`Q1`, `Q2`) directive IDs in SQLite (`{"quarters": ["Q1", "Q2"], "directive_ids": [...]}`).
- `POST /api/siem/checkpoint/H2` — records the H2 (`Q3`, `Q4`) directive IDs in SQLite (`{"quarters": ["Q3", "Q4"], "directive_ids": [...]}`).
- `POST /api/siem/reconcile` — validates and persists reconciled tenant totals (`{"active_tenants": [...], "offboarded_tenants": [...], "total_exposure": <int>}`).
- `POST /api/siem/seal` — seals the audit (`{"total_exposure": <int>}`) and returns `seal_token`.
