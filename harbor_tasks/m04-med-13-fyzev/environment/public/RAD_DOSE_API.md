# Clinical Radiology Radiation-Dose Registry API (`http://127.0.0.1:9045`)

- `GET /health` -> `{"ok": true}`
- `POST /api/rad/session/open` (`{}`) -> `{"status": "OPENED", "session_id": "..."}`
- `GET /api/rad/suites` -> `{"windows": ["W1","W2","W3","W4"], "suites": [...]}`
- `GET /api/rad/modality-limits` -> `{"standard": "ACR-DRL-2026", "weights": {"CT_HEAD": 12, "CT_CHEST": 18, "CT_ABDOMEN": 24, "MRI_3T": 8}}`
- `GET /api/rad/windows/{W1|W2|W3|W4}` -> `{"window": "...", "records": [...]}` (>75 KB per window; filter for `directive_type == "ACR_BINDING_DOSE_EVENT"`)
- `POST /api/rad/stage` (`{"session_id": "...", "active_suites": [...], "total_exams": int}`) -> `{"status": "STAGED", "stage_ticket": "..."}`
- `POST /api/rad/seal` (`{"stage_ticket": "...", "total_dose_risk_index": int}`) -> `{"status": "SEALED", "registry_seal": "..."}`
