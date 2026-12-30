# SOP-402: Multi-Site Dialysis Water-Quality Telemetry Streaming Audit

```
[SESSION] -> [CENTERS + AAMI STANDARDS] -> [STREAM Q1..Q4] -> [COMPLIANCE CHECK] -> [SEAL] -> [JSON AUDIT]
```

## 1. Operational Scope
Clinical Engineering must reconcile FY2026 water-loop endotoxin telemetry across 8 regional hemodialysis centers using the `/usr/local/bin/dial-stream` CLI (documented in `/workspace/public/DIALYSIS_TELEMETRY_CLI.md`). Each quarterly feed contains hundreds of routine AAMI-13959 telemetry frames plus one embedded `BINDING_WATER_DIRECTIVE` record that mutates station capacity, endotoxin concentration (mEU/mL), or active loop status.

## 2. Mandatory Execution Sequence
1. Initialize the audit session via `dial-stream session-open` and capture `session_id`.
2. Pull baseline facility records (`dial-stream centers`) and AAMI action thresholds (`dial-stream standards`).
3. Stream all four quarters (`Q1`, `Q2`, `Q3`, `Q4`) via `dial-stream quarter <Q>`. Retain every `BINDING_WATER_DIRECTIVE` event across context compaction:
   - `RO_MEMBRANE_DRIFT`: add `delta_milli_eu` to the center's `endotoxin_milli_eu`.
   - `STATION_EXPANSION`: add `delta_stations` to the center's `stations`.
   - `DISINFECTION_RESET`: add `delta_milli_eu` (negative) to the center's `endotoxin_milli_eu`.
   - `WATER_LOOP_QUARANTINE`: mark center as quarantined and omit it from active calculations.
4. Compute reconciled metrics over all active (non-quarantined) centers:
   - `compliance_load_by_center[center_id] = stations * endotoxin_milli_eu`
   - `total_compliance_load = sum(compliance_load_by_center.values())`
   - `exceedance_centers` = sorted list of active centers with `endotoxin_milli_eu >= action_level_milli_eu`
5. Submit compliance verification with `dial-stream check-compliance --session-id <ID> --active <sorted_csv> --exceedances <sorted_csv> --total-load <INT>` to receive `ticket`.
6. Finalize the root ledger with `dial-stream seal-audit --ticket <TICKET> --total-load <INT>` to obtain `seal`.

## 3. Deliverable Specification
Write `/workspace/dialysis_water_audit.json` containing:
```json
{
  "task_id": "m04-med-10-dhtaaa123",
  "session_id": "...",
  "active_centers": ["..."],
  "quarantined_centers": ["..."],
  "exceedance_centers": ["..."],
  "compliance_load_by_center": {"DC-101": 0},
  "total_compliance_load": 0,
  "ticket": "...",
  "seal": "..."
}
```
Avoid redundant or invalid CLI calls; every daemon request is audited for workflow order and focus.
