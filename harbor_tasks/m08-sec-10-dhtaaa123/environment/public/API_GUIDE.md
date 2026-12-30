# Three-Shift Isolation Register API Guide
Base URL: `http://127.0.0.1:8830` | Quota: **70 HTTP calls**
- `GET /api/shift1/intake` — Shift-1 baseline (`tenant`, `ticket`, `cursor`, `intake_checksum`, `items`, `log_pages`).
- `GET /api/shift1/log?page=<0..3>` — Paginated Shift-1 SOC audit log (`410 Gone` after `/api/shift1/end`).
- `POST /api/shift1/end` — Closes Shift 1; returns Shift 2 `shift_token`.
- `POST /api/shift2/resume` — Header `X-Shift-Token`; body `{"case_id", "tenant", "ticket", "cursor", "intake_checksum"}`.
- `GET /api/shift2/bulletin?page=<0..1>` — Header `X-Shift-Token`; paginated Shift-2 policy bulletin (`410 Gone` after `/api/shift2/end`).
- `GET /api/shift2/deltas/{case_id}` — Unordered Shift-2 deltas (`seq`, `rev`, `label`, `item`, `status`).
- `POST /api/shift2/end` — Header `X-Shift-Token`; closes Shift 2 and returns Shift 3 `shift_token`.
- `GET /api/shift3/rollbacks` — Header `X-Shift-Token` (Shift 3); lists rollbacks and `handoff_note`.
- `POST /api/shift3/finalize` — Header `X-Shift-Token` (Shift 3); body `{"cases", "reverted", "throttled_items", "shift1_audit_code"}`; returns `seal`.
