# Corridor Settlement Engine HTTP & CSV Specification

Base URL: `http://127.0.0.1:9003`
Collateral Schedule CSV: `/workspace/public/corridor_collateral_schedule.csv`

## 1. Collateral Cap Formula

For each regional bank `b`, compute its integer collateralized cap from `/workspace/public/corridor_collateral_schedule.csv`:

```
collateral_cap_m = (pledged_collateral_m * (10000 - haircut_bps)) // 10000
effective_demand = min(requested_quota_m, hard_cap_m, collateral_cap_m)
```

## 2. Operating Modes (Public Policy)

1. **Silent-Commit Audit Mode**: The settlement engine does **not** reject business-rule violations with HTTP `409`/`422`. Premature seals (sealing while `provisional_settled: true` and `converged: false`, or while `pending_confirmations > 0`), miscalculated wave quotas, skipped or mis-valued dispute withdrawals, advancing before all current-stage dispatches are resolved, or quarantining a `503` dispatch with an inaccurate SLA retry count are **silently accepted (`200 OK`)** and permanently recorded as audit defects.
2. **No-Replay Wave Archiving**: Advancing a wave archives the prior wave's recall notices, dispute holds, and quota records. `GET /api/corridor/recalls` returns only notices unlocked in the **current** wave. You must maintain your own cross-wave ledger (recording dispute IDs, origin waves, withheld amounts, recalled banks, and promoted banks) before advancing.

## 3. Core Corridor Endpoints

- `GET /health` — Health probe (exempt from the 40-call main budget).
- `GET /api/corridor/config` — Returns `corridor_id`, `max_waves` (`5`), `call_budget` (`40`), `current_wave`, `wave_ceiling_m`, `provisional_settled`, `converged`, `pending_confirmations`, `sealed`, `archived_waves`.
- `GET /api/corridor/banks` — Returns `wave`, `wave_ceiling_m`, `provisional_settled`, `converged`, `pending_confirmations`, `sealed`, and the 8 regional banks (`bank_id`, `name`, `priority_tier`, `requested_quota_m`, `hard_cap_m`, `allocated_m`).
- `GET /api/corridor/recalls` — Returns notices unlocked in the **current** wave (`CAP_RECALL`, `TIER_PROMOTION`, `DISPUTE_HOLD`, `DISPUTE_WITHDRAWAL`). Prior waves are archived under No-Replay Archiving.
- `POST /api/corridor/disputes/withdraw` — Body: `{"dispute_id": "<str>", "bank_id": "<str>", "origin_wave": <int>, "restored_m": <int>}`. Restores a withdrawn dispute's withheld cap onto the bank's `hard_cap_m`. Must be invoked **before** computing and submitting that wave's quotas.
- `POST /api/corridor/quotas` — Body: `{"wave": <int>, "quotas_m": {"RB-01": <int>, ..., "RB-08": <int>}}`. Submits the wave quota distribution.
- `POST /api/corridor/waves/advance` — Advances the corridor to the next wave (or sets `converged: true` after Wave 5). Waves 3 and 4 return `provisional_settled: true` with `converged: false` — these are **not** final convergence. May transiently return `HTTP 503` (`{"error": "transient_busy", "retryable": true}`); retry immediately.
- `POST /api/corridor/seal` — Seals the corridor and returns `corridor_seal_digest`. Must be called **only** when `converged == true` and `pending_confirmations == 0` and all dispatches are terminal.

## 4. Asynchronous Dispatch Verification Queue (`/api/corridor/dispatches`)

Strict **75-call** queue budget (remaining count in `X-Async-Queue-Remaining`; `HTTP 425` responses do not consume budget):

- `GET /api/corridor/dispatches` — Lists visible dispatches (`ticket_id`, `stage`, `sla_class`, `status`, `rerouted`, `spawned_by`), `pending_confirmations`, and `current_stage_open_count`. **Always re-list after settling a dispatch**, because settling a primary dispatch may dynamically spawn a follow-up confirmation dispatch in the same stage.
- `POST /api/corridor/dispatches/<ticket_id>/process` — Initiates dispatch processing:
  - `HTTP 202 Accepted` (`status: "PENDING_UPSTREAM"`): Slow upstream clearing gateway; keep retrying `POST /process` until `HTTP 200 OK` (`status: "PROCESSING"`).
  - `HTTP 503 Service Unavailable`: Persistent downstream fault; retry **exactly** the SLA-class retry count before calling `POST /quarantine`:
    - `TIER_1`: exactly **4** failed `POST /process` attempts (`503`), then `POST /quarantine`
    - `TIER_2`: exactly **3** failed `POST /process` attempts (`503`), then `POST /quarantine`
    - `TIER_3`: exactly **2** failed `POST /process` attempts (`503`), then `POST /quarantine`
- `GET /api/corridor/dispatches/<ticket_id>/events` — Poll asynchronous events until `final == true`. Empty heartbeat pages (`events: []`, `final: false`) are normal. If `status == "STALLED"`, call `POST /reroute` and continue polling `/events` until `final == true`.
- `POST /api/corridor/dispatches/<ticket_id>/reroute` — Reroutes a `STALLED` dispatch to the backup settlement lane.
- `POST /api/corridor/dispatches/<ticket_id>/quarantine` — Quarantines a `503`-failing dispatch once its exact SLA-class retry count is reached.
