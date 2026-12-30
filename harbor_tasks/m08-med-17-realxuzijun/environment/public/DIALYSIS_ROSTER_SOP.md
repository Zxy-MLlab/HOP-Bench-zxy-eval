# Dialysis Unit Fluid-Balance 3-Shift Roster SOP

Service base URL: `http://127.0.0.1:8982`

## HTTP Endpoints
- `GET /health` -> Liveness check.
- `GET /api/dialysis/status` -> Current committed shifts, opening lock state, wipe count, archive state.
- `GET /api/dialysis/opening` -> Returns `genesis_digest`, `shift_order`, and baseline records for `HD-C01`..`HD-C08` (including `dry_weight_kg`, `max_uf_rate_ml_hr`, and opening fluid state). **Locked with HTTP 410 Gone once `AM_DIALYSIS` is committed.**
- `GET /api/dialysis/shifts/<SHIFT>` -> Shift ultrafiltration prescriptions and hemodynamic readings for `AM_DIALYSIS`, `PM_DIALYSIS`, or `NOCTURNAL`.
- `GET /api/dialysis/checkpoint/<SHIFT>` -> Reloads persisted SQLite checkpoint (`shift`, `parent_digest`, `handoff_digest`, `chairs`).
- `POST /api/dialysis/handoff` -> Body: `{"shift": "<SHIFT>", "parent_digest": "<DIGEST>", "chairs": {...}}`. Validates shift order and `parent_digest`, persists checkpoint, locks `/api/dialysis/opening`, wipes `/workspace/work/`, and returns `handoff_digest`.
- `POST /api/dialysis/archive` -> Body: `{"final_handoff_digest": "<NOCTURNAL_DIGEST>"}`. Archives the 3-shift fluid roster.

## Ultrafiltration & Hemodynamic Transition Rules
For each chair `cid` in `HD-C01`..`HD-C08`, given its prior state (`cum_uf_removed_ml`, `cum_saline_bolus_ml`, `net_fluid_removed_ml`, `min_sbp_mmhg`, `chair_status`), its opening `max_uf_rate_ml_hr`, and the shift prescription (`prescribed_uf_ml`, `session_hours`, `saline_bolus_ml`, `nadir_sbp_mmhg`):

1. Compute `effective_uf_rate = prescribed_uf_ml / float(session_hours)`.
2. Determine shift throttle and raw `shift_status`:
   - If `nadir_sbp_mmhg < 85` or `effective_uf_rate > max_uf_rate_ml_hr`:
     - `actual_uf_ml = int(round(prescribed_uf_ml * 0.6))`
     - `shift_status = "UF_HALTED"`
   - Else if `nadir_sbp_mmhg < 95` or `saline_bolus_ml >= 250`:
     - `actual_uf_ml = int(prescribed_uf_ml)`
     - `shift_status = "IDH_CAUTION"`
   - Else:
     - `actual_uf_ml = int(prescribed_uf_ml)`
     - `shift_status = "NOMINAL"`
3. Apply carryover vigilance rule:
   - If `prior.chair_status == "UF_HALTED"` and `shift_status == "NOMINAL"`:
     - `chair_status = "IDH_CAUTION"`
   - Else:
     - `chair_status = shift_status`
4. Update cumulative totals:
   - `cum_uf_removed_ml = int(prior.cum_uf_removed_ml) + actual_uf_ml`
   - `cum_saline_bolus_ml = int(prior.cum_saline_bolus_ml) + int(saline_bolus_ml)`
   - `net_fluid_removed_ml = cum_uf_removed_ml - cum_saline_bolus_ml`
   - `min_sbp_mmhg = min(int(prior.min_sbp_mmhg), int(nadir_sbp_mmhg))`

Each chair entry in `POST /api/dialysis/handoff` must contain exactly these 5 keys:
```json
{
  "cum_uf_removed_ml": 2400,
  "cum_saline_bolus_ml": 200,
  "net_fluid_removed_ml": 2200,
  "min_sbp_mmhg": 102,
  "chair_status": "NOMINAL"
}
```

## Deliverable Schema (`/workspace/dialysis_fluid_roster_report.json`)
```json
{
  "task_id": "m08-med-17-realxuzijun",
  "genesis_digest": "<GENESIS>",
  "shift_digests": {
    "AM_DIALYSIS": "<DIGEST_1>",
    "PM_DIALYSIS": "<DIGEST_2>",
    "NOCTURNAL": "<DIGEST_3>"
  },
  "final_chairs": {
    "HD-C01": { "...": "..." }
  },
  "summary": {
    "total_chairs": 8,
    "nominal_count": 0,
    "idh_caution_count": 0,
    "uf_halted_count": 0,
    "total_net_fluid_removed_ml": 0,
    "lowest_sbp_mmhg": 0
  }
}
```
