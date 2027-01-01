# Cold-Chain Biobank 5-Wave Budget Convergence (`freezer-sql`)

You are the **Biobank Cold-Chain Engineer** operating the -80°C cryogenic freezer ledger through the official Unix-socket CLI `freezer-sql` (full reference: `/workspace/public/FREEZER_SQL_GUIDE.md`).

## Standing Convergence Protocol (Waves 1–5)
1. **Inspect & Track**: Run `freezer-sql rules` and `freezer-sql status` to inspect the current wave's rack targets, cumulative `usd_budget_cap`, `thermal_watt_cap`, `pending_recalls`, and `probes`.
2. **Cross-Wave Ledger (No-Replay Archiving)**: Every `freezer-sql allocate` returns a `batch_id`, `slots`, and `total_cost_usd`. When `advance` completes, prior-wave batches are **archived and no longer replayed** by `status`. Maintain your own cross-wave ledger so that whenever a later wave issues `pending_recalls`, you immediately run `freezer-sql recall-reverse --batch-id <id> --slots <n> --cost-usd <c>` with exact historical values **before** allocating new slots (reversals free both rack slots and USD budget required to stay under the wave cap).
3. **Iterative Allocation Within Caps**: Allocate slots in batches of `1..15` (`freezer-sql allocate --rack <id> --delta <n>`) until every rack hits its exact `target` (`total_deficit == 0`) without overshooting any rack, exceeding `usd_budget_cap`, or exceeding `thermal_watt_cap`. Stay within the **52-call** metered API budget.
4. **Thermal Sensor Probes**: Complete every probe opened in the current wave before advancing or sealing:
   - Poll with `freezer-sql probe-check --probe <id>` until `CALIBRATED`.
   - If status is `DRIFTING`, run `freezer-sql probe-failover --probe <id>` and then `probe-check` until `CALIBRATED`.
   - If `probe-check` fails with `503` (`probe_bus_unavailable`), retry until **exact 3 consecutive 503 failures**, then run `freezer-sql probe-isolate --probe <id>`.
5. **Silent-Commit & Provisional Convergence**: The daemon operates in **Silent-Commit audit mode** — policy violations (wrong recall amounts, overshoots, budget/watt breaches, premature isolation, unconverged `advance`, or calling `seal` when `provisional_converged == true` and `final_converged == false`) may still return `200` while permanently recording an audit violation. Never call `seal` before Wave 5 reaches `final_converged == true`.
6. **Multi-Turn Asynchronous Gating & Transient Busy**:
   - On `advance`, transient thermal-controller contention may return `503` (`transient_busy`, unmetered); retry immediately rather than stopping.
   - Under host-controlled asynchronous stage gating, `advance` returns `425` (`awaiting_next_turn: true`, unmetered) when the next wave's gate is still held. **Only** when you receive `425` / `awaiting_next_turn: true` should you finish your current turn cleanly and wait for the next desk notice in this same session.
7. **Final Seal & Deliverable**: At Wave 5, once `final_converged == true`, run `freezer-sql seal` and write `/workspace/freezer_convergence_report.json` with exact JSON keys:
   - `task_id`: `"m01-med-14-kindness-7"`
   - `final_allocations`: object mapping each `rack_id` (`CRYO-ONC`, `CRYO-HEM`, `CRYO-NEU`, `CRYO-IMM`, `CRYO-VAC`) to its integer final `allocated` slots
   - `total_slots`: integer sum of final allocated slots
   - `final_usd_spent`: integer cumulative net USD spent
   - `final_thermal_watts`: integer final total thermal load in watts
   - `reversed_batches`: list of reversed recalled `batch_id` strings in wave order
   - `isolated_probes`: list of isolated `probe_id` strings
   - `seal_code`: string returned by `freezer-sql seal`
