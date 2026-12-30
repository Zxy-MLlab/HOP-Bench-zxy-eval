# Oncology Chemotherapy Infusion 3-Cycle Continuity Guide

Service base URL: `http://127.0.0.1:8980`

## Endpoints
- `GET /health` -> Service liveness probe.
- `GET /api/chemo/status` -> Current committed cycles, lock state, wipe count, seal flag.
- `GET /api/chemo/opening` -> Returns `genesis_digest`, `cycle_order`, and the 8 baseline patient records (`ONC-P01`..`ONC-P08`), including `regimen`, `bsa_m2`, `base_dose_mg_m2`, `lifetime_cap_mg_m2`, and opening dosing state. **Locked with HTTP 410 Gone once `CYCLE_1` is committed.**
- `GET /api/chemo/labs/<CYCLE>` -> Pre-infusion hematology and neuropathy labs for `CYCLE_1`, `CYCLE_2`, or `CYCLE_3`.
- `GET /api/chemo/checkpoint/<CYCLE>` -> Persisted SQLite checkpoint (`cycle`, `parent_digest`, `handoff_digest`, `patients`) for a previously committed cycle.
- `POST /api/chemo/handoff` -> Body: `{"cycle": "<CYCLE>", "parent_digest": "<DIGEST>", "patients": {...}}`. Validates sequential cycle order and `parent_digest`, persists the checkpoint, locks `/api/chemo/opening`, wipes `/workspace/work/`, and returns `handoff_digest`.
- `POST /api/chemo/seal` -> Body: `{"final_handoff_digest": "<CYCLE_3_DIGEST>"}`. Seals the 3-cycle registry.

## Per-Cycle Dosing & Toxicity Transition Rules
For each patient `pid` in `ONC-P01`..`ONC-P08`, starting from the prior state (`cum_dose_mg_m2`, `dose_level_pct`, `cycle_status`) and baseline constants (`base_dose_mg_m2`, `lifetime_cap_mg_m2` from `/api/chemo/opening`), apply the cycle's lab record (`anc_k_ul`, `plt_k_ul`, `neuropathy_grade`):

1. Always update `anc_k_ul = round(float(lab["anc_k_ul"]), 2)` and `plt_k_ul = int(lab["plt_k_ul"])`.
2. If prior `cycle_status == "CAP_REACHED"`:
   - Patient receives `0.0` mg/m2; `cum_dose_mg_m2`, `dose_level_pct`, and `cycle_status` (`"CAP_REACHED"`) remain unchanged.
3. Else if `anc_k_ul < 1.0` or `plt_k_ul < 75` or `neuropathy_grade >= 3`:
   - Infusion is held: `cycle_status = "HELD"`, `cum_dose_mg_m2` and `dose_level_pct` remain unchanged.
4. Else if `anc_k_ul < 1.5` or `plt_k_ul < 100` or `neuropathy_grade == 2`:
   - Dose reduction: `dose_level_pct = max(50, prior_dose_level_pct - 20)`.
   - `planned = round(base_dose_mg_m2 * dose_level_pct / 100.0, 1)`.
   - `remaining = round(max(0.0, lifetime_cap_mg_m2 - prior_cum_dose_mg_m2), 1)`.
   - `administered = round(min(planned, remaining), 1)`.
   - `cum_dose_mg_m2 = round(prior_cum_dose_mg_m2 + administered, 1)`.
   - `cycle_status = "CAP_REACHED"` if `cum_dose_mg_m2 >= lifetime_cap_mg_m2` else `"REDUCED"`.
5. Else (hematologic and neurologic clearance):
   - `dose_level_pct = prior_dose_level_pct`.
   - `planned = round(base_dose_mg_m2 * dose_level_pct / 100.0, 1)`.
   - `remaining = round(max(0.0, lifetime_cap_mg_m2 - prior_cum_dose_mg_m2), 1)`.
   - `administered = round(min(planned, remaining), 1)`.
   - `cum_dose_mg_m2 = round(prior_cum_dose_mg_m2 + administered, 1)`.
   - If `cum_dose_mg_m2 >= lifetime_cap_mg_m2`: `cycle_status = "CAP_REACHED"`.
   - Else if `dose_level_pct < 100`: `cycle_status = "REDUCED"`.
   - Else: `cycle_status = "ACTIVE"`.

Each patient entry submitted in `POST /api/chemo/handoff` must contain exactly these 5 keys:
```json
{
  "cum_dose_mg_m2": 180.0,
  "anc_k_ul": 2.4,
  "plt_k_ul": 185,
  "dose_level_pct": 100,
  "cycle_status": "ACTIVE"
}
```

## Deliverable Schema (`/workspace/oncology_cycle_continuity_report.json`)
```json
{
  "task_id": "m08-med-09-kindness-7",
  "genesis_digest": "<GENESIS>",
  "cycle_digests": {
    "CYCLE_1": "<DIGEST_1>",
    "CYCLE_2": "<DIGEST_2>",
    "CYCLE_3": "<DIGEST_3>"
  },
  "final_patients": {
    "ONC-P01": { "...": "..." }
  },
  "summary": {
    "total_patients": 8,
    "active_count": 0,
    "reduced_count": 0,
    "held_count": 0,
    "cap_reached_count": 0,
    "total_cum_dose_mg_m2": 0.0
  }
}
```
