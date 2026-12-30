# FX Swap Rollover Streaming API (`http://127.0.0.1:9032`)

- `GET /api/fx/desks` — Baseline 8 FX swap desks (`desk_id`, `pair`, `notional_m`, `rollover_bps`) and `quarters`.
- `GET /api/fx/policy` — Cost parameters (`basis_multiplier_usd`, `surcharge_threshold_m`, `liquidity_surcharge_usd`).
- `GET /api/fx/stream/<Q1|Q2|Q3|Q4>` — Dynamic quarterly FX swap rollover telemetry (~78 KB each, >300 KB total). Filter `event_class == "BINDING_TREASURY_DIRECTIVE"` (`SPREAD_REPRICE`, `NOTIONAL_TRIM`, `NOTIONAL_EXPAND`, `DESK_FREEZE`).
- `POST /api/fx/attest` — Body `{"active_desks": [...], "total_rollover_cost_usd": <int>}` -> returns `{"status": "ATTESTED", "seal": "..."}`.
