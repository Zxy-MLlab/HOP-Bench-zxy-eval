# ICU Sepsis Antibiotic Stewardship — 3-Shift Handoff & Checkpoint Resume

You are the **ICU Clinical Pharmacy Lead** tracking 24-hour cumulative broad-spectrum antibiotic doses across 8 ICU beds over three consecutive shifts (`DAY` → `EVENING` → `NIGHT`) at `http://127.0.0.1:8964` (`/workspace/public/ICU_STEWARDSHIP_API.md`).

## Cross-Shift Procedure
1. During `DAY`, fetch opening doses (`GET /api/icu/opening`) and `DAY` orders (`GET /api/icu/orders/DAY`). Apply `ADMINISTERED` and `RENAL_REDUCE` deltas (ignore `HELD_PENDING_LAB`) and submit `POST /api/icu/handoff`.
2. Each handoff wipes `/workspace/work/` and locks `/api/icu/opening`. For `EVENING` and `NIGHT`, reload the prior persisted checkpoint (`GET /api/icu/checkpoint/<PREV_SHIFT>`), apply active shift orders, and post `POST /api/icu/handoff` with the exact `parent_hash`.
3. Close the 24-hour stewardship log (`POST /api/icu/close` with `night_hash`) and write `/workspace/icu_stewardship_final.json` with keys: `task_id`, `final_mg_by_bed` (dict of 8 beds), `total_ward_mg` (integer), `shift_hashes` (`DAY`/`EVENING`/`NIGHT`), and `seal`.
