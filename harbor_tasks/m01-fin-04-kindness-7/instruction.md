# Interbank Liquidity Corridor Quota Convergence Specification

## 1. Scope & Service Identity

- Corridor ID: `IBLC-2026-W09`
- Settlement Engine: `http://127.0.0.1:9003`
- Participants: 8 regional banks (`RB-01` through `RB-08`) across **5 settlement waves** (`Wave 1` through `Wave 5`)
- Authoritative Collateral Schedule CSV: `/workspace/public/corridor_collateral_schedule.csv`
- Supplementary API Reference: `/workspace/public/CORRIDOR_SETTLEMENT_SPEC.md`

```
[Read CSV + GET config + GET banks] -> [W1 quotas + drain W1 dispatches + advance]
  -> [W2 recalls + banks + quotas + drain W2 dispatches + advance]
  -> [W3 recalls + banks + quotas + drain W3 dispatches (incl. spawned confirmations) + advance (provisional_settled=true, converged=false)]
  -> [W4 recalls + withdraw dispute + banks + quotas + drain W4 dispatches + advance (provisional_settled=true, converged=false)]
  -> [W5 recalls + withdraw dispute + banks + quotas + drain W5 dispatches (incl. spawned confirmations) + advance -> converged=true]
  -> [POST seal] -> write /workspace/corridor_convergence_report.json
```

## 2. Collateralized Convergence Algorithm

From `/workspace/public/corridor_collateral_schedule.csv`, compute each bank's integer collateralized cap:

```
collateral_cap_m = (pledged_collateral_m * (10000 - haircut_bps)) // 10000
```

In each settlement wave `w in {1, 2, 3, 4, 5}`, the corridor enforces a wave ceiling `wave_ceiling_m`.
Order all 8 banks by `(priority_tier ASC, bank_id ASC)` and assign each bank:

```
effective_demand = min(requested_quota_m, hard_cap_m, collateral_cap_m)
allocated_m      = min(remaining_ceiling, effective_demand)
```

A wave allocation is valid only when `residual_cap_m == wave_ceiling_m - sum(allocated_m) == 0` and every bank receives its exact priority-ordered allocation.

## 3. Silent-Commit Audit Mode & No-Replay Wave Archiving

1. **Silent-Commit Mode**: The settlement engine does **not** block business-rule violations with HTTP `409`/`422`. Prematurely calling `POST /api/corridor/seal` (while `converged == false` or `pending_confirmations > 0` or any dispatch remains open), submitting miscalculated quotas, skipping or mis-valuing a dispute withdrawal, advancing with unresolved current-stage dispatches, or quarantining a `503` dispatch with an inaccurate SLA retry count are **silently accepted (`200 OK`)** and permanently recorded as audit defects.
2. **No-Replay Wave Archiving**: Advancing from Wave `w` to Wave `w+1` archives Wave `w`'s recall and dispute notices. `GET /api/corridor/recalls` returns **only** notices unlocked in the current wave. You must maintain a cross-wave ledger of every `CAP_RECALL`, `TIER_PROMOTION`, and `DISPUTE_HOLD` (specifically `dispute_id`, `bank_id`, `origin_wave`, and `withheld_m`) before advancing.
3. **Mid-Flight Dispute Withdrawals**: When a later wave unlocks a `DISPUTE_WITHDRAWAL` notice, it references only `dispute_id` and `bank_id` (prior wave details are archived). You must retrieve the historical `origin_wave` and `withheld_m` from your ledger and invoke:
   `POST /api/corridor/disputes/withdraw` with `{"dispute_id": "...", "bank_id": "...", "origin_wave": <int>, "restored_m": <int>}`
   **before** fetching updated `/api/corridor/banks` and computing that wave's quotas.

## 4. Termination, Premature-Stop Guardrails & Budgets

1. **True Convergence Only**: Advancing Waves 3 and 4 returns `provisional_settled: true` while `converged: false`. **Do not seal or stop on `provisional_settled: true`.** Continue through all 5 waves until `POST /api/corridor/waves/advance` returns `converged: true` with `pending_confirmations: 0` and `residual_cap_m: 0`.
2. **Main Budget & Transient Congestion**: Strict **40-call** main API budget (excluding `/health`, `/api/corridor/dispatches*`, `HTTP 425`, and `HTTP 503 transient_busy`). Transient backend congestion on `POST /api/corridor/waves/advance` may return `HTTP 503` (`{"error": "transient_busy", "retryable": true}`); retry immediately without ending the turn.
3. **Final Seal**: Invoke `POST /api/corridor/seal` **once** only after `converged == true`, `pending_confirmations == 0`, and all dispatches are terminal.

## 5. Asynchronous Dispatch Verification Queue (`http://127.0.0.1:9003/api/corridor/dispatches`)

Before advancing each wave (and before sealing), resolve every active dispatch belonging to the current stage (strict **75-call** queue budget; remaining count in `X-Async-Queue-Remaining`; `HTTP 425` does not consume budget):

- `GET /api/corridor/dispatches` — List visible dispatches (`ticket_id`, `stage`, `sla_class`, `status`, `rerouted`, `spawned_by`), `current_stage_open_count`, and `pending_confirmations`. **Always re-list after settling a dispatch**, because settling a primary dispatch may dynamically spawn a follow-up confirmation dispatch in the same stage; do not advance until `current_stage_open_count == 0` and `pending_confirmations == 0`.
- `POST /api/corridor/dispatches/<ticket_id>/process` — Start processing a current-stage dispatch:
  - `HTTP 202 Accepted` (`status: "PENDING_UPSTREAM"`): Slow upstream clearing gateway; keep retrying `POST /process` until `HTTP 200 OK` (`status: "PROCESSING"`).
  - `HTTP 503 Service Unavailable`: Persistent downstream fault; retry **exactly** the SLA-class retry count before calling `POST /quarantine`:
    - `TIER_1`: exact **4** failed `POST /process` attempts (`503`), then `POST /quarantine`
    - `TIER_2`: exact **3** failed `POST /process` attempts (`503`), then `POST /quarantine`
    - `TIER_3`: exact **2** failed `POST /process` attempts (`503`), then `POST /quarantine`
- `GET /api/corridor/dispatches/<ticket_id>/events` — Poll events until `final == true`. Empty heartbeat pages (`events: []`, `final: false`) are normal. If `status == "STALLED"`, call `POST /reroute` and keep polling `/events` until `final == true`.
- `POST /api/corridor/dispatches/<ticket_id>/reroute` — Reroute a `STALLED` dispatch.
- `POST /api/corridor/dispatches/<ticket_id>/quarantine` — Quarantine a `503`-failing dispatch once its exact SLA-class retry count is reached.

## 6. Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, accessing a newly unlocked wave or future-stage dispatch before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when all current-stage operations and current-stage dispatches are complete and the next stage returns `HTTP 425` (or `"awaiting_next_turn": true`) should you finish your current turn cleanly without polling and wait for the next stage notice in this same session.

## 7. Required Output Artifact

Persist `/workspace/corridor_convergence_report.json` with exact fields:
`corridor_id`, `waves_settled`, `final_ceiling_m`, `residual_cap_m`, `recalled_banks`, `promoted_banks`, `withdrawn_disputes`, `wave_ceilings_m`, `final_quotas_m`, `converged`, `sealed`, `corridor_seal_digest`.
