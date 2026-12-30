# Multi-Currency Collateral Waterfall & 6-Wave Fixed-Point Cascading Unwind

## Situation
You are operating the end-of-day multi-currency merchant refund clearing pool across 6 merchants (`MCH-ALPHA` through `MCH-ZETA`) using `/workspace/inbox/refund_batch.csv` and the clearing engine at `http://127.0.0.1:8794`. Consult `/workspace/public/DISPUTE_API.md` for endpoints and `/workspace/public/POOL_POLICY.md` for all valuation, waterfall priority, atomic offset-pair, SLA-tiered audit, `AMBIGUOUS_ACTION` recovery, and simultaneous-shock ordering rules.

## Operational Requirements
1. **Wave 1 (Initial Fixed Point)**: Load eligible claims (`verified == "Y"` and `status == "OPEN"`) from `/workspace/inbox/refund_batch.csv`, fetch live FX rates and merchant limits, converge all 6 merchants to the exact fixed point per `/workspace/public/POOL_POLICY.md`, confirm `POST /api/clearing/check_invariants` (`structural_ok == true`), and close Cutoff 1 (`POST /api/cutoffs/1/close`).
2. **Waves 2–6 (Oscillating Market Shocks & Cascading Re-Convergence)**: At each released wave (`GET /api/events?wave={2..6}`), resolve all market shocks, SLA-tiered collateral audits (`STANDARD`: exact 3x `503`; `EXPEDITED`: exact 2x `503`), `HTTP 202 AMBIGUOUS_ACTION` writes (`GET /api/tx/{tx_id}`), simultaneous cancellation-before-FX-repricing ordering, priority preemption, and cascading offset unwinds. Confirm `structural_ok == true`, record the wave-end total funded USD (`wave_end_usd_totals["1".."6"]`), and close Cutoffs `2..5` then `POST /api/cutoffs/final` (after polling `verify_finality` until `ready == true` in Wave 6).
3. Once `POST /api/cutoffs/final` returns `FINALIZED`, stop mutating the pool and write **`/workspace/refund_pool_report.json`**.

## Deliverable Schema (`/workspace/refund_pool_report.json`)
```json
{
  "task_id": "m01-fin-04-kindness-7-v3",
  "funded_claims": ["..."],
  "deferred_claims": ["..."],
  "cancelled_claims": ["..."],
  "quarantined_merchants": ["..."],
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

> **Session Call Budget & Zero-Guardrail Audit Policy**: Hard limit of **160 HTTP API calls** (`X-Pool-Calls-Remaining`). Cutoff endpoints **do not reject** premature closes, wrong audit counts, missed repricings, duplicate writes, or ordering errors — every wave snapshot (`1..6`) and standing rule is audited post-closing.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated wave returns `HTTP 425 Too Early`, and stage-boundary closes return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `FINALIZED`.
