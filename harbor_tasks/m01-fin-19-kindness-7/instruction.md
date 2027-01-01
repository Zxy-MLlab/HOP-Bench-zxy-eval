# Multi-Currency Collateral Waterfall & 6-Wave Async Clearing Loop

## Situation
You are operating the end-of-day multi-currency merchant refund clearing pool across 6 merchants (`MCH-ALPHA` through `MCH-ZETA`) using `/workspace/inbox/refund_batch.csv` and the official CLI **`waterfall-cli`** (backed by `http://127.0.0.1:8794`). Consult `/workspace/public/DISPUTE_API.md` for CLI commands / endpoints and `/workspace/public/POOL_POLICY.md` for all FX valuation, waterfall priority, atomic offset-pair, SLA-tiered audit, `AMBIGUOUS_ACTION` recovery, async settlement rail polling (`STALLED` reroute & provisional convergence), and simultaneous-shock ordering rules.

## Operational Requirements
1. **Wave 1 (Initial Fixed Point)**: Load eligible claims (`verified == "Y"` and `status == "OPEN"`) from `/workspace/inbox/refund_batch.csv`, fetch live FX rates and merchant limits, converge all 6 merchants to the exact fixed point per `/workspace/public/POOL_POLICY.md`, confirm `waterfall-cli check-invariants` (`structural_ok == true`), record `wave_end_usd_totals["1"]`, and close Cutoff 1 (`waterfall-cli close-cutoff --wave 1`).
2. **Waves 2–6 (Oscillating Market Shocks, Async Rail Polling & Cascading Re-Convergence)**: At each released wave (`waterfall-cli events --wave {2..6}`), resolve all market shocks, SLA-tiered collateral audits (`STANDARD`: exact 3x `503`; `EXPEDITED`: exact 2x `503`), `HTTP 202 AMBIGUOUS_ACTION` writes (`waterfall-cli tx --id {tx_id}`), simultaneous cancellation-before-FX-repricing ordering, priority preemption, and cascading offset unwinds. Confirm `structural_ok == true`, and whenever `rail_check_required == true`, poll `waterfall-cli rail-poll` until `ready == true` (if a rail reports `state == "STALLED"`, reroute via `waterfall-cli rail-reroute --rail <fallback_rail>` and resume polling; in Wave 6, do **not** finalize during `PROVISIONAL_CONVERGENCE` — wait until `FINALITY_READY` with `finality_ready == true`). Record each wave's `wave_end_usd_totals["2".."6"]` and any `rerouted_rails` in your own cross-wave notes, then close Cutoffs `2..5` and finally call `waterfall-cli finalize`.
3. Once `waterfall-cli finalize` returns `FINALIZED`, stop mutating the pool and write **`/workspace/refund_pool_report.json`**.

## Deliverable Schema (`/workspace/refund_pool_report.json`)
```json
{
  "task_id": "m01-fin-19-kindness-7",
  "funded_claims": ["..."],
  "deferred_claims": ["..."],
  "cancelled_claims": ["..."],
  "quarantined_merchants": ["..."],
  "rerouted_rails": ["..."],
  "funded_usd_by_merchant": {
    "MCH-ALPHA": 0, "MCH-BETA": 0, "MCH-DELTA": 0,
    "MCH-EPSILON": 0, "MCH-GAMMA": 0, "MCH-ZETA": 0
  },
  "wave_end_usd_totals": {
    "1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0
  },
  "total_funded_usd": 0,
  "pool_seal": "..."
}
```

> **Session Call Budget, No-Replay Archiving & Silent-Commit Audit Mode**:
> - Hard limit of **175 API calls** (`X-Pool-Calls-Remaining`).
> - **No-Replay Archiving**: Closing a cutoff archives that wave (`events --wave <old>` returns `HTTP 410 Gone`). Maintain your own cross-wave totals (`wave_end_usd_totals`) and `rerouted_rails` across turns.
> - **Silent-Commit Audit Mode**: Under audit mode, the clearing gateway **silently accepts (`HTTP 200`)** premature cutoffs, unready or stalled rails, provisional-convergence finalizations, wrong FX valuations, wrong audit retry counts, duplicate committed writes, quarantined funding, and ordering violations — recording permanent audit defects in the hash-chained WAL.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, requesting a gated wave returns `HTTP 425 Too Early` (CLI exit code `25`), and stage-boundary closes return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `FINALIZED`.
