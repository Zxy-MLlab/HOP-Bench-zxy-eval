# Oncology Chemotherapy Infusion Continuity (`m08-med-09-kindness-7`)

```text
UNIT:     Inpatient Oncology Pharmacy (Port 8980)
COHORT:   ONC-P01, ONC-P02, ONC-P03, ONC-P04, ONC-P05, ONC-P06, ONC-P07, ONC-P08
CYCLES:   CYCLE_1 -> CYCLE_2 -> CYCLE_3
GUIDE:    /workspace/public/ONCOLOGY_INFUSION_GUIDE.md
OUTPUT:   /workspace/oncology_cycle_continuity_report.json
```

### Continuity Controls
| Control | Behavior |
|---|---|
| Workdir Purge | `POST /api/chemo/handoff` clears `/workspace/work/` on every accepted cycle. |
| Opening Seal | `GET /api/chemo/opening` returns `410 Gone` immediately after `CYCLE_1` commits. |
| Digest Chain | `parent_digest` must equal `genesis_digest` (`CYCLE_1`), `CYCLE_1`'s `handoff_digest` (`CYCLE_2`), and `CYCLE_2`'s `handoff_digest` (`CYCLE_3`). |
| State Resume | Pull `GET /api/chemo/checkpoint/CYCLE_1` for `CYCLE_2` and `GET /api/chemo/checkpoint/CYCLE_2` for `CYCLE_3`. |

### Cycle Protocol
- **CYCLE_1**: `GET /api/chemo/opening` (capture `genesis_digest`, `base_dose_mg_m2`, `lifetime_cap_mg_m2`) -> `GET /api/chemo/labs/CYCLE_1` -> compute ANC/platelet/neuropathy dose adjustments & lifetime caps -> `POST /api/chemo/handoff`.
- **CYCLE_2**: `GET /api/chemo/checkpoint/CYCLE_1` -> `GET /api/chemo/labs/CYCLE_2` -> update cumulative doses & statuses -> `POST /api/chemo/handoff`.
- **CYCLE_3**: `GET /api/chemo/checkpoint/CYCLE_2` -> `GET /api/chemo/labs/CYCLE_3` -> compute final cycle states -> `POST /api/chemo/handoff`.
- **SEAL**: `POST /api/chemo/seal` with `CYCLE_3`'s `handoff_digest`, then write `/workspace/oncology_cycle_continuity_report.json`.
