# Regional Biobank Cold-Chain Deviation Policy

- CLI Tool: `/usr/local/bin/bio-stream`
- Monitored Units: `CRYO-A1` .. `CRYO-A8` across four telemetry windows (`W1` .. `W4`).
- Routine probe heartbeats carry `record_type == "CRYO_PROBE_SAMPLE"`.
- Binding deviations carry `record_type == "COLDCHAIN_DEVIATION_EVENT"`:
  - `LN2_VALVE_DRIFT` / `SENSOR_RECALIBRATION`: add `delta_excursion_min` to `excursion_minutes`.
  - `ALIQUOT_TRANSFER`: add `delta_aliquots` to `stored_aliquots`.
  - `UNIT_CONDEMNED`: remove unit from viable pool.

## Viability Degradation Index (Viable Units Only)
- `degradation_index = (stored_aliquots * excursion_minutes * risk_unit_per_min[specimen_type]) // 10`
- If final `excursion_minutes >= critical_excursion_min`, add `thermal_shock_penalty_units`.
