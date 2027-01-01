# Biobank Cold-Chain Convergence CLI (`freezer-sql`)

All operations communicate with the root-isolated SQLite daemon over the Unix Domain Socket (`/run/colddb/freezer.sock`) using JSON-RPC 2.0. Non-200 responses print structured JSON to `stderr` and exit with a non-zero exit code.

## Standing Budgets & Limits
- **Total Waves**: 5 (`Wave 1` .. `Wave 5`)
- **API Call Budget**: **52 metered calls** across all 5 waves (`health`, `rules`, `425` gate holds, and `503 transient_busy` retries are unmetered; `503` probe bus checks are metered).
- **Single-Batch Cap**: **15 slots** per `allocate` call (`1 <= delta <= 15`).
- **Per-Wave Caps**: Every `allocate` must stay within each rack's `target`, the wave's cumulative `usd_budget_cap`, and the wave's `thermal_watt_cap`.

## Commands
- `freezer-sql health` — Verify daemon connectivity (unmetered).
- `freezer-sql rules` — Print active convergence and audit rules (unmetered).
- `freezer-sql status` — Inspect current wave, remaining API budget, racks (`allocated`, `target`, `deficit`, `unit_cost_usd`, `watt_per_slot`), `usd_spent`/`usd_budget_cap`, `thermal_watts`/`thermal_watt_cap`, `pending_recalls`, `probes`, `provisional_converged`, and `final_converged`.
- `freezer-sql allocate --rack <RACK-ID> --delta <1..15>` — Allocate slots to a rack. Returns `batch_id`, `slots`, `unit_cost_usd`, `total_cost_usd`, and updated totals.
- `freezer-sql recall-reverse --batch-id <BATCH-ID> --slots <N> --cost-usd <C>` — Reverse a recalled prior-wave batch using the exact `slots` and `total_cost_usd` recorded when that batch was created.
- `freezer-sql probe-check --probe <PROBE-ID>` — Advance/poll a thermal probe check.
- `freezer-sql probe-failover --probe <PROBE-ID>` — Switch a `DRIFTING` probe to its backup thermal channel.
- `freezer-sql probe-isolate --probe <PROBE-ID>` — Isolate a persistently failing probe after **exact 3 consecutive 503 probe-bus failures**.
- `freezer-sql advance` — Archive the current wave's batches and transition to the next wave (`1 -> 2 -> 3 -> 4 -> 5`).
- `freezer-sql seal` — Seal the final converged ledger **only** at Wave 5 when `final_converged == true`.

## Silent-Commit & No-Replay Policy
1. **No-Replay Archiving**: Calling `advance` archives all batches from the completed wave. Subsequent `status` calls do not replay archived batch amounts, and `pending_recalls` only identifies `(batch_id, wave_id, rack_id)`. Maintain a local cross-wave ledger of every `batch_id`, `slots`, and `total_cost_usd` you create.
2. **Silent-Commit Audit Mode**: Under Silent-Commit auditing, violations (exceeding batch cap, rack overshoot, exceeding USD or thermal watt caps, wrong recall reversal figures, premature/wrong probe isolation, advancing while unconverged, or sealing during provisional convergence) may still return HTTP/RPC `200` while permanently recording an audit defect.
