# NICU Ventilator Parameter 3-Shift Continuity Manual

CLI Tool: `/usr/local/bin/nicu-shift` (talks to root daemon on `http://127.0.0.1:8979`).

## Session & Persistence Rules
1. Three nursing shifts execute in strict sequence: `DAY` -> `SWING` -> `NIGHT`.
2. Every committed shift handoff (`nicu-shift handoff ...`):
   - Persists the 8 bassinets' ventilator parameters to SQLite and returns a `handoff_digest`.
   - **Wipes `/workspace/work/`** (all temporary scratch files in `/workspace/work/` are deleted).
   - **Locks `opening`** (`nicu-shift opening` / `GET /api/nicu/opening` returns HTTP `410 Gone` after `DAY` commits).
3. Downstream shifts (`SWING`, `NIGHT`) MUST reload the prior shift's persisted checkpoint via `nicu-shift checkpoint <PRIOR_SHIFT>` and supply its `handoff_digest` as `--parent-digest`.

## CLI Commands
- `nicu-shift opening` — Returns `genesis_digest`, `shift_order`, and the 8 opening bassinets (`NICU-B01`..`NICU-B08`). Locked (`410`) after `DAY` handoff.
- `nicu-shift orders <DAY|SWING|NIGHT>` — Returns the 8 respiratory titration orders (`fio2_delta`, `peep_delta`, `pip_delta`, `rr_delta`, `abg_pco2_mmhg`, `note`) for the shift.
- `nicu-shift handoff --shift <SHIFT> --parent-digest <DIGEST> --file <JSON_PATH>` (or `--payload '<JSON>'`) — Commits the shift handoff.
- `nicu-shift checkpoint <DAY|SWING|NIGHT>` — Reloads the persisted checkpoint (`shift`, `parent_digest`, `handoff_digest`, `bassinets`) for a committed shift.
- `nicu-shift close --final-digest <NIGHT_HANDOFF_DIGEST>` — Closes the 24-hour NICU continuity log.

## Deterministic Ventilator Titration Rules
For each bassinet (`NICU-B01`..`NICU-B08`) at each shift, starting from `opening` (for `DAY`) or the reloaded prior shift checkpoint (for `SWING` and `NIGHT`):

1. `fio2_pct = max(21, min(100, prev_fio2_pct + fio2_delta))`
2. `peep_cmh2o = round(max(4.0, min(10.0, prev_peep_cmh2o + peep_delta)), 1)`
3. `pip_cmh2o = max(12, min(34, prev_pip_cmh2o + pip_delta))`
4. `rr_bpm = max(15, min(65, prev_rr_bpm + rr_delta))`
5. `driving_pressure = round(pip_cmh2o - peep_cmh2o, 1)`
6. `oxygenation_alert` (priority order):
   - `"HIGH_O2_ESCALATION"` if `fio2_pct >= 60` or `driving_pressure >= 18.0`
   - else `"HYPERCAPNIA_WATCH"` if `abg_pco2_mmhg > 55`
   - else `"WEANING_STABLE"`

## Final Deliverable
After `nicu-shift close` succeeds, write `/workspace/nicu_ventilator_continuity_report.json`:
```json
{
  "task_id": "m08-med-07-realxuzijun",
  "shifts_completed": ["DAY", "SWING", "NIGHT"],
  "chain_digests": {
    "DAY": "...",
    "SWING": "...",
    "NIGHT": "..."
  },
  "final_bassinets": {
    "NICU-B01": {
      "fio2_pct": 28,
      "peep_cmh2o": 5.5,
      "pip_cmh2o": 17,
      "rr_bpm": 36,
      "driving_pressure": 11.5,
      "oxygenation_alert": "WEANING_STABLE"
    }
  },
  "high_o2_escalation_count": 0,
  "hypercapnia_watch_count": 0,
  "weaning_stable_count": 0,
  "mean_fio2_pct": 0.0,
  "max_driving_pressure": 0.0
}
```
where `mean_fio2_pct` is `round(sum(fio2_pct) / 8, 2)` and `max_driving_pressure` is `round(max(driving_pressure), 1)`.
