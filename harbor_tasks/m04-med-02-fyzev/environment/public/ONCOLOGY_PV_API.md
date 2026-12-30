# Oncology Pharmacovigilance Streaming API (`http://127.0.0.1:8966`)
- `GET /api/trial/cohorts` — Baseline 8 cohorts (`cohort_id`, `patients`, `dose_mg`) and `quarters`.
- `GET /api/trial/stream/<Q1|Q2|Q3|Q4>` — Quarterly CRA monitoring stream (~55 KB each; >220 KB total). Extract `tag == "BINDING_PROTOCOL"` (`DOSE_REDUCE`, `ENROLL_EXPAND`, `SAE_HALT`).
- `POST /api/trial/attest` — Body `{"active_cohorts": [...], "total_exposure_mg": <int>}` -> `seal`.
