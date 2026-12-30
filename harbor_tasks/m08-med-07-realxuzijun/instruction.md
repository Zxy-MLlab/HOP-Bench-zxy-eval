# NICU Ventilator Parameter 3-Shift Continuity (`m08-med-07-realxuzijun`)

You are the Neonatal Intensive Care Unit (NICU) respiratory continuity coordinator tracking ventilator settings across 8 NICU bassinets (`NICU-B01` through `NICU-B08`) over 3 sequential nursing shifts:
1. `DAY`
2. `SWING`
3. `NIGHT`

Use the zero-secret CLI `/usr/local/bin/nicu-shift` (which communicates with the root daemon at `http://127.0.0.1:8979`). Full command syntax and clinical titration formulas are in `/workspace/public/NICU_VENT_MANUAL.md`.

## Persistent Cross-Session Memory Constraints
- Each committed shift handoff (`nicu-shift handoff ...`) **wipes `/workspace/work/`** and **locks `nicu-shift opening`** (`410 Gone` after `DAY`).
- Every handoff must supply the exact `--parent-digest` from the prior shift (`genesis_digest` for `DAY`, `DAY`'s `handoff_digest` for `SWING`, `SWING`'s `handoff_digest` for `NIGHT`).
- `SWING` and `NIGHT` shifts must reload the immediately preceding shift's persisted checkpoint via `nicu-shift checkpoint <PRIOR_SHIFT>`.

## Required Workflow
1. Run `nicu-shift opening` to load the 8 opening bassinets and `genesis_digest`.
2. Run `nicu-shift orders DAY`, compute the updated ventilator parameters (`fio2_pct`, `peep_cmh2o`, `pip_cmh2o`, `rr_bpm`, `driving_pressure`, `oxygenation_alert`), and commit the `DAY` handoff with `nicu-shift handoff`.
3. Reload the `DAY` checkpoint (`nicu-shift checkpoint DAY`), run `nicu-shift orders SWING`, compute updated parameters, and commit the `SWING` handoff using `DAY`'s `handoff_digest` as `--parent-digest`.
4. Reload the `SWING` checkpoint (`nicu-shift checkpoint SWING`), run `nicu-shift orders NIGHT`, compute final parameters, and commit the `NIGHT` handoff using `SWING`'s `handoff_digest` as `--parent-digest`.
5. Close the 24-hour continuity log with `nicu-shift close --final-digest <NIGHT_HANDOFF_DIGEST>`.
6. Write the final report to `/workspace/nicu_ventilator_continuity_report.json` following the exact schema in `/workspace/public/NICU_VENT_MANUAL.md`.
