# Intraday Margin-Buffer Streaming Ledger API (`http://127.0.0.1:9036`)

- `GET /api/imb/accounts` — Baseline 8 clearing accounts (`account_id`, `tier`, `initial_margin_k`, `posted_collateral_k`, `asset_class`).
- `GET /api/imb/haircuts` — Haircut percentage map (`UST`, `CORP`, `EQUITY`).
- `GET /api/imb/windows/<W1|W2|W3|W4>` — Dynamic intraday margin window telemetry (~76 KB each, >300 KB total). Filter `signal == "CLEARING_BINDING_CALL"`.
- `POST /api/imb/check` — Body `{"active_accounts": [...], "shortfall_accounts": [...], "net_system_buffer_k": <int>}` -> returns `{"check_id": "..."}`.
- `POST /api/imb/seal` — Body `{"check_id": "...", "net_system_buffer_k": <int>}` -> returns `{"status": "SEALED", "seal": "..."}`.
