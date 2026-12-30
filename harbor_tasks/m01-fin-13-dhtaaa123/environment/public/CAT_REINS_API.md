# Catastrophe Reinsurance Settlement HTTP API (`http://127.0.0.1:9005`)

Every request to `/api/v1/*` increments the session counter against the 40-request budget.

- `GET /api/v1/program` — Returns catastrophe program metadata (`event_id`, `target_ceded_usd`, `current_wave`, `residual_gap_usd`, `converged`, `calls_used`, `call_budget`).
- `GET /api/v1/treaties` — Returns all 8 reinsurance treaties (`treaty_id`, `reinsurer`, `layer_band`, `ceded_usd`, `max_limit_usd`, `available_limit_usd`).
- `GET /api/v1/adjustments` — Returns the active wave's pending/applied loss-adjuster clawbacks and the recommended `topup_plan`.
- `POST /api/v1/treaties/{treaty_id}/clawback` — Applies the pending adjuster clawback for `{treaty_id}` in the current wave.
- `POST /api/v1/treaties/{treaty_id}/topup` — Body: `{"amount_usd": <int>}`. Adds residual recovery top-up to `{treaty_id}` within `max_limit_usd`.
- `POST /api/v1/waves/advance` — Closes the current wave (requires 0 pending clawbacks and 0 residual gap) and unlocks the next wave or sets `converged: true`.
- `GET /api/v1/convergence/check` — Verifies convergence, zero residual gap, and budget compliance.
- `POST /api/v1/settlement/close` — Seals the converged catastrophe settlement and returns the authoritative closing payload including `settlement_digest`.
