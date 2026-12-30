# Trauma Center Massive Transfusion Protocol (MTP) 3-Phase Handoff Manual

Thin CLI: `/usr/local/bin/mtp-handoff` (daemon: `http://127.0.0.1:8981`)

## CLI Commands & Backing Endpoints
- `mtp-handoff opening` (`GET /api/mtp/opening`) -> Returns `genesis_digest`, `phase_order`, and baseline state for `TRM-B01`..`TRM-B08`. **Locked with HTTP 403 Forbidden once `ED_ARRIVAL` is committed.**
- `mtp-handoff status` (`GET /api/mtp/status`) -> Current committed phases, lock flag, wipe count, and closed status.
- `mtp-handoff orders <PHASE>` (`GET /api/mtp/orders/<PHASE>`) -> Transfusion & fluid administration deltas for `ED_ARRIVAL`, `OR_HEMOSTASIS`, or `ICU_STABILIZE`.
- `mtp-handoff checkpoint <PHASE>` (`GET /api/mtp/checkpoint/<PHASE>`) -> Reloads persisted SQLite checkpoint (`phase`, `parent_digest`, `handoff_digest`, `bays`).
- `mtp-handoff handoff --phase <PHASE> --parent-digest <DIGEST> (--file <PATH> | --payload <JSON>)` (`POST /api/mtp/handoff`) -> Persists phase handoff, wipes `/workspace/work/`, locks opening, and returns `handoff_digest`.
- `mtp-handoff close --final-digest <ICU_DIGEST>` (`POST /api/mtp/close`) -> Closes the 3-phase MTP resuscitation log.

## Clinical Resuscitation Calculation Rules
For each bay `TRM-B01`..`TRM-B08`, given its prior state (`prbc_units`, `ffp_units`, `plt_packs`, `crystalloid_ml`, `lactate_mmol`) and the phase order (`add_prbc`, `add_ffp`, `add_plt`, `add_crystalloid_ml`, `lactate_delta`, `txa_given`):

1. `prbc_units = prior.prbc_units + int(order["add_prbc"])`
2. `ffp_units = prior.ffp_units + int(order["add_ffp"])`
3. `plt_packs = prior.plt_packs + int(order["add_plt"])`
4. `crystalloid_ml = prior.crystalloid_ml + int(order["add_crystalloid_ml"])`
5. `txa_bonus = 0.3 if bool(order["txa_given"]) else 0.0`
6. `lactate_mmol = round(max(0.5, float(prior.lactate_mmol) + float(order["lactate_delta"]) - txa_bonus), 1)`
7. `prbc_to_ffp_gap = prbc_units - ffp_units`
8. Determine `mtp_alert`:
   - `"CRITICAL_COAG"` if `lactate_mmol >= 4.5` or `prbc_to_ffp_gap >= 3` or (`prbc_units >= 6` and `plt_packs < 2`)
   - else `"RATIO_DRIFT"` if `prbc_to_ffp_gap >= 2` or `lactate_mmol >= 3.0` or `crystalloid_ml >= 3000`
   - else `"BALANCED"`

Each bay entry in `handoff` must contain exactly these 6 fields:
```json
{
  "prbc_units": 4,
  "ffp_units": 4,
  "plt_packs": 2,
  "crystalloid_ml": 1500,
  "lactate_mmol": 2.4,
  "mtp_alert": "BALANCED"
}
```

## Final Deliverable Schema (`/workspace/mtp_resuscitation_handoff_report.json`)
```json
{
  "task_id": "m08-med-16-realxuzijun",
  "genesis_digest": "<GENESIS>",
  "phase_digests": {
    "ED_ARRIVAL": "<DIGEST_1>",
    "OR_HEMOSTASIS": "<DIGEST_2>",
    "ICU_STABILIZE": "<DIGEST_3>"
  },
  "final_bays": {
    "TRM-B01": { "...": "..." }
  },
  "summary": {
    "total_bays": 8,
    "balanced_count": 0,
    "ratio_drift_count": 0,
    "critical_coag_count": 0,
    "total_prbc_units": 0,
    "total_ffp_units": 0,
    "total_plt_packs": 0,
    "max_lactate_mmol": 0.0
  }
}
```
