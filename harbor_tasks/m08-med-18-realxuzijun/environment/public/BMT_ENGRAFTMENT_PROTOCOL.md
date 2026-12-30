# Pediatric Oncology BMT Engraftment 3-Week Protocol

## CLI Reference (`/usr/local/bin/bmt-ledger`)
The daemon listens on `http://127.0.0.1:8983`. All commands emit JSON to stdout:

- `bmt-ledger opening` — returns `genesis_digest` (`GENESIS-BMT-M08-18`), `week_order`, and baseline `patients` (`BMT-P01`..`BMT-P08`). Permanently locked (`HTTP 410`) after `WEEK_1` handoff.
- `bmt-ledger labs <WEEK>` — returns weekly lab deltas for `WEEK_1`, `WEEK_2`, or `WEEK_3`.
- `bmt-ledger snapshot <WEEK>` — reloads the persisted snapshot (`week`, `parent_digest`, `handoff_digest`, `patients`) committed for `<WEEK>`.
- `bmt-ledger handoff --week <WEEK> --parent-digest <DIGEST> (--payload <JSON> | --file <PATH>)` — persists the updated 8-patient map, wipes `/workspace/work/`, locks `opening`, and returns `handoff_digest`.
- `bmt-ledger seal --final-digest <WEEK_3_DIGEST>` — seals the 3-week ledger after `WEEK_3` is committed.
- `bmt-ledger status` — inspects current ledger status (optional; do not spam).

## Weekly Engraftment Formulas
Given each patient's prior state (`anc_cells_ul`, `platelets_k_ul`, `donor_chimerism_pct`, `gvhd_grade`, `consec_anc_ge_500`) and the week's lab record (`anc_delta`, `g_csf_boost`, `plt_delta`, `plt_transfusion_units`, `chimerism_delta_pct`, `gvhd_delta`):

1. `anc_cells_ul = max(0, prev_anc + anc_delta + g_csf_boost)` (int)
2. `platelets_k_ul = max(5, prev_plt + plt_delta + 12 * plt_transfusion_units)` (int)
3. `donor_chimerism_pct = round(min(100.0, max(0.0, prev_chimerism + chimerism_delta_pct)), 1)` (float)
4. `gvhd_grade = min(4, max(0, prev_gvhd + gvhd_delta))` (int)
5. `consec_anc_ge_500 = (prev_consec + 1) if anc_cells_ul >= 500 else 0` (int)
6. `engraftment_tier` (first matching rule):
   - `"GRAFT_FAILURE_RISK"` if `donor_chimerism_pct < 50.0` or (`anc_cells_ul < 200` and `gvhd_grade >= 3`)
   - `"SEVERE_GVHD_ALERT"` if `gvhd_grade >= 3`
   - `"FULL_ENGRAFTMENT"` if `anc_cells_ul >= 500` and `platelets_k_ul >= 50` and `donor_chimerism_pct >= 90.0` and `gvhd_grade <= 1`
   - `"NEUTROPHIL_ENGRAFTED"` if `anc_cells_ul >= 500` and `donor_chimerism_pct >= 75.0`
   - `"RECOVERING"` otherwise

Each patient entry submitted in `handoff` must contain exactly these 6 keys:
`anc_cells_ul`, `platelets_k_ul`, `donor_chimerism_pct`, `gvhd_grade`, `consec_anc_ge_500`, `engraftment_tier`.

## Final Report Schema (`/workspace/pediatric_bmt_engraftment_ledger.json`)
```json
{
  "task_id": "m08-med-18-realxuzijun",
  "genesis_digest": "GENESIS-BMT-M08-18",
  "weekly_digests": {
    "WEEK_1": "<24-char hex>",
    "WEEK_2": "<24-char hex>",
    "WEEK_3": "<24-char hex>"
  },
  "final_patients": {
    "BMT-P01": {
      "anc_cells_ul": 0,
      "platelets_k_ul": 0,
      "donor_chimerism_pct": 0.0,
      "gvhd_grade": 0,
      "consec_anc_ge_500": 0,
      "engraftment_tier": "..."
    }
  },
  "tier_summary": {
    "FULL_ENGRAFTMENT": ["..."],
    "NEUTROPHIL_ENGRAFTED": ["..."],
    "RECOVERING": ["..."],
    "SEVERE_GVHD_ALERT": ["..."],
    "GRAFT_FAILURE_RISK": ["..."]
  },
  "mean_week3_chimerism_pct": 0.0,
  "high_risk_patients": ["..."]
}
```
- Lists in `tier_summary` and `high_risk_patients` must be sorted ascending by patient ID.
- `high_risk_patients` is the sorted union of `SEVERE_GVHD_ALERT` and `GRAFT_FAILURE_RISK` at `WEEK_3`.
- `mean_week3_chimerism_pct` is `round(sum(donor_chimerism_pct) / 8, 2)`.
