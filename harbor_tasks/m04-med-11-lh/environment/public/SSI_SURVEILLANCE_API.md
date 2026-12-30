# SSI Surveillance HTTP API (`http://127.0.0.1:9043`)

| Method | Endpoint | Description |
| --- | --- | --- |
| POST | `/api/ssi/window/open` | Opens surveillance filing window; returns `window_id`. |
| GET | `/api/ssi/departments` | Returns 8 surgical departments (`dept_id`, `specialty`, `procedures`, `observed_ssi`, `risk_tier`). |
| GET | `/api/ssi/risk-weights` | Returns `weights` mapping `LOW`, `MOD`, `HIGH` to burden multipliers. |
| GET | `/api/ssi/cohorts/{C1..C4}` | Streams ~275 post-op review records (>75 KB per cohort) with one `NHSN_BINDING_ADJUDICATION` record. |
| POST | `/api/ssi/stage` | Body: `{"window_id", "active_departments", "total_procedures"}` -> returns `stage_token`. |
| POST | `/api/ssi/commit` | Body: `{"stage_token", "total_weighted_burden"}` -> commits to SQLite ledger and returns `seal`. |
