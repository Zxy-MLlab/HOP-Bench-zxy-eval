# DLP Reconciliation HTTP Service (`http://127.0.0.1:9053`)

- `GET /api/dlp/units` — returns `exempt_endpoint_factor`, `periods`, and the 8 baseline business units (`unit_id`, `division`, `active_channels`, `sensitivity_score`, `exempt_endpoints`).
- `GET /api/dlp/period/<P1|P2|P3|P4>` — streams DLP classifier telemetry with one embedded `DLP_POLICY_OVERRIDE`.
- `POST /api/dlp/digest/<P1|P2|P3|P4>` — persists the extracted `override_id` to SQLite (`{"override_id": "..."}`).
- `POST /api/dlp/validate` — validates reconciled totals in SQLite (`{"active_units": [...], "divested_units": [...], "total_exfiltration_exposure": <int>}`).
- `POST /api/dlp/attest` — seals the reconciliation (`{"total_exfiltration_exposure": <int>}`) and returns `dlp_seal`.
