> **TRANSFUSION MEDICINE AUDIT DIRECTIVE — AABB WASTAGE RECONCILIATION**
> Task ID: `m04-med-12-lh` | Tooling: `/usr/local/bin/bld-stream` | Reference: `/workspace/public/BLOOD_AUDIT_CLI.md`

### Phase A — Initialization & Baseline Inventory
- Run `bld-stream recon-start` to obtain `recon_id`.
- Fetch baseline inventory across all 8 satellites via `bld-stream satellites`.
- Retrieve per-unit component replacement tariffs (`RBC`, `PLT`, `FFP`) via `bld-stream tariffs`.

### Phase B — Four-Period Stream Ingestion (`P1` through `P4`)
Invoke `bld-stream period P1`, `P2`, `P3`, and `P4`. Each response streams roughly 80 KB of routine temperature ticks; filter for `"tag": "AABB_BINDING_VARIANCE"` and apply:
- `COLD_CHAIN_EXCURSION`: add `delta_wasted` to `wasted_units`.
- `EMERGENCY_TRANSFER_IN`: add `delta_issued` to `issued_units`.
- `SALVAGE_RECLASSIFY`: add `delta_wasted` (negative) to `wasted_units`.
- `SATELLITE_OFFLINE`: exclude that satellite from the active network.

### Phase C — Valuation, Attestation & Sign-Off
For active satellites only:
`wastage_cost_by_satellite_usd[id] = wasted_units * unit_tariffs_usd[component]`
`total_issued_units = sum(issued_units)`
`total_wastage_cost_usd = sum(wastage_cost_by_satellite_usd.values())`

Execute `bld-stream validate-wastage --recon-id <ID> --active <sorted_csv> --total-issued <INT>` to capture `val_token`, then attest via `bld-stream attest --val-token <TOK> --total-wastage-cost-usd <INT>` to capture `seal`.

Emit `/workspace/blood_utilization_audit.json` containing:
- `task_id` (`"m04-med-12-lh"`)
- `recon_id`
- `active_satellites` (sorted list)
- `offline_satellites` (sorted list)
- `wastage_cost_by_satellite_usd` (object)
- `total_issued_units` (int)
- `total_wastage_cost_usd` (int)
- `val_token`
- `seal`
