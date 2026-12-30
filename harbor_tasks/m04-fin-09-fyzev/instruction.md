# FX Swap Rollover Audit (`127.0.0.1:9032`)

Reconcile annual rollover costs across `FXD-01`..`FXD-08` (see `/workspace/public/FX_ROLLOVER_SPEC.md`).

1. `GET /api/fx/desks` and `GET /api/fx/policy`.
2. Stream `GET /api/fx/stream/Q1`..`Q4` sequentially; apply every `BINDING_TREASURY_DIRECTIVE` (`SPREAD_REPRICE`, `NOTIONAL_TRIM`, `NOTIONAL_EXPAND`, `DESK_FREEZE`).
3. Active desk cost: `notional_m * rollover_bps * basis_multiplier_usd` (+ `liquidity_surcharge_usd` if `notional_m >= surcharge_threshold_m`).
4. `POST /api/fx/attest` (`active_desks`, `total_rollover_cost_usd`), then save `/workspace/fx_swap_rollover_audit.json` (`task_id`, `active_desks`, `frozen_desks`, `cost_by_desk_usd`, `total_rollover_cost_usd`, `seal`).
