# Corridor Settlement Engine HTTP Specification

Base URL: `http://127.0.0.1:9003`

## Endpoints

- `GET /health` — Health probe (exempt from the 17-call budget).
- `GET /api/corridor/config` — Returns `corridor_id`, `max_waves`, `call_budget`, `current_wave`, `wave_ceiling_m`, `converged`, `sealed`.
- `GET /api/corridor/banks` — Returns `wave`, `wave_ceiling_m`, and the 8 regional banks (`bank_id`, `name`, `priority_tier`, `requested_quota_m`, `hard_cap_m`, `allocated_m`).
- `GET /api/corridor/recalls` — Returns all liquidity recalls and priority adjustments unlocked up to the current wave.
- `POST /api/corridor/quotas` — Body: `{"wave": <int>, "quotas_m": {"RB-01": <int>, ..., "RB-08": <int>}}`. Submits the wave quota distribution.
- `POST /api/corridor/waves/advance` — Validates the current wave's quota vector (zero residual cap and exact tier priority) and unlocks the next wave, or sets `converged: true` after Wave 3.
- `POST /api/corridor/seal` — Seals the converged corridor and returns the authoritative `corridor_seal_digest`.
