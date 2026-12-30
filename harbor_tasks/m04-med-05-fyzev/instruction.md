# Biobank QA SOP: Cryo-Freezer Cold-Storage Deviation Audit

> **Compliance Notice:** All queries against the regional biobank repository must pass through `/usr/local/bin/bio-stream`. Policy definitions are mirrored in `/workspace/public/BIOBANK_COLDCHAIN_SOP.md`.

## Audit Checklist

- [ ] **Inspect Unit Inventory:** Invoke `bio-stream freezers` to capture baseline `specimen_type`, `stored_aliquots`, and `excursion_minutes` for `CRYO-A1` through `CRYO-A8`.
- [ ] **Retrieve Stability Weights:** Invoke `bio-stream stability` for per-specimen `risk_unit_per_min` multipliers.
- [ ] **Retrieve Thermal-Shock Policy:** Invoke `bio-stream policy` for `critical_excursion_min` and `thermal_shock_penalty_units`.
- [ ] **Replay Deviation Windows (`W1` -> `W2` -> `W3` -> `W4`):** Invoke `bio-stream window W1`, `W2`, `W3`, and `W4` in exact sequence. Filter out `CRYO_PROBE_SAMPLE` heartbeats and apply every `COLDCHAIN_DEVIATION_EVENT`:
  - `LN2_VALVE_DRIFT` and `SENSOR_RECALIBRATION` shift `excursion_minutes` by `delta_excursion_min`.
  - `ALIQUOT_TRANSFER` shifts `stored_aliquots` by `delta_aliquots`.
  - `UNIT_CONDEMNED` disqualifies the freezer from the viable storage roster.
- [ ] **Certify Aggregate Degradation Index:** For every viable freezer, calculate `(stored_aliquots * excursion_minutes * risk_unit_per_min[specimen_type]) // 10`, adding `thermal_shock_penalty_units` if final `excursion_minutes >= critical_excursion_min`. Submit via:
  `bio-stream certify --viable-freezers <sorted_csv> --total-degradation-index <int>`
- [ ] **Publish QA Artifact:** Write `/workspace/biobank_coldchain_audit.json` with keys `task_id` (`"m04-med-05-fyzev"`), `viable_freezers`, `condemned_freezers`, `degradation_by_freezer`, `total_degradation_index`, and `seal`.
