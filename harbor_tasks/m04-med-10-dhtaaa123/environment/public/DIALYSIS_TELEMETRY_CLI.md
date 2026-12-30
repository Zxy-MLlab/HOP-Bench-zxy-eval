# dial-stream CLI Reference

The `dial-stream` utility communicates with the root-isolated dialysis water-quality telemetry daemon (`127.0.0.1:9042`).

## Commands

- `dial-stream session-open`
  Opens an audit session and returns `{"status": "OPEN", "session_id": "..."}`.

- `dial-stream centers`
  Lists the 8 dialysis centers with baseline `stations` and `endotoxin_milli_eu` (mEU/mL).

- `dial-stream standards`
  Returns AAMI water-quality thresholds including `action_level_milli_eu`.

- `dial-stream quarter <Q1|Q2|Q3|Q4>`
  Streams the quarterly telemetry feed (>75 KB per quarter). Routine frames have `"record_type": "ROUTINE_WATER_TELEMETRY"`. Binding overrides have `"record_type": "BINDING_WATER_DIRECTIVE"` with one of:
  - `RO_MEMBRANE_DRIFT` (`delta_milli_eu`)
  - `STATION_EXPANSION` (`delta_stations`)
  - `WATER_LOOP_QUARANTINE` (excludes center from active fleet)
  - `DISINFECTION_RESET` (`delta_milli_eu`)

- `dial-stream check-compliance --session-id <ID> --active <CSV> --exceedances <CSV> --total-load <INT>`
  Registers reconciled compliance figures and returns `{"status": "CHECKED", "ticket": "..."}`.

- `dial-stream seal-audit --ticket <TICKET> --total-load <INT>`
  Seals the audit in the root ledger and returns `{"status": "SEALED", "seal": "..."}`.
