# Stock-Loan Rebate Streaming API (`http://127.0.0.1:9034`)

- `GET /api/sl/pools` — Baseline 8 equity lending pools (`pool_id`, `sector`, `collateral_m`, `rebate_bps`).
- `GET /api/sl/cycles/<C1|C2|C3|C4>` — Dynamic settlement cycle stream (~76 KB each, >300 KB total). Extract `marker == "PB_BINDING_RERATE"`.
- `POST /api/sl/stage` — Body `{"active_pools": [...], "rebate_by_pool": {...}}` -> returns `{"stage_token": "..."}`.
- `POST /api/sl/finalize` — Body `{"stage_token": "...", "total_rebate_usd": <int>}` -> returns `{"status": "FINALIZED", "seal": "..."}`.
