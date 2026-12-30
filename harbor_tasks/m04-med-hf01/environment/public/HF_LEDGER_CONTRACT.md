# Heart-Failure Telemetry Readmission-Risk Ledger API (`http://127.0.0.1:9047`)

- `GET /health` -> `{"ok": true}`
- `POST /api/hf/ledger/open` (`{}`) -> `{"status": "OPENED", "ledger_id": "..."}`
- `GET /api/hf/clinics` -> `{"quarters": ["Q1","Q2","Q3","Q4"], "clinics": [...]}`
- `GET /api/hf/risk-multipliers` -> `{"multipliers": {"NYHA_II": 14, "NYHA_III": 22, "NYHA_IV": 35}}`
- `GET /api/hf/benchmark-cap` -> `{"clinic_penalty_cap": 600}`
- `GET /api/hf/quarters/{Q1|Q2|Q3|Q4}` -> `{"quarter": "...", "records": [...]}` (>75 KB per quarter; filter for `marker == "HF_BINDING_RECONCILIATION"`)
- `POST /api/hf/stage` (`{"ledger_id": "...", "active_clinics": [...], "total_discharges": int}`) -> `{"status": "STAGED", "stage_key": "..."}`
- `POST /api/hf/commit` (`{"stage_key": "...", "total_capped_penalty": int}`) -> `{"status": "COMMITTED", "ledger_seal": "..."}`
