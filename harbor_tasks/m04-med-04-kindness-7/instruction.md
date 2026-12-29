# Regional ICU Antimicrobial Surveillance — Clinical Protocol

The Infection Prevention Consortium tracks broad-spectrum antimicrobial Days of Therapy (DOT) across eight critical-care units (`ICU-01` through `ICU-08`) served by `http://127.0.0.1:9039`. Consult `/workspace/public/ICU_STEWARDSHIP_PROTOCOL.md` if you need a formula reference.

## Clinical Surveillance Workflow

- **Cohort & Policy Initialization**
  - Query `GET /api/abx/wards` first to pull baseline `drug_class` and `dot_days` for each hospital ICU.
  - Query `GET /api/abx/ddd-factors` next to collect the stewardship `weight_by_class` multipliers.
  - Query `GET /api/abx/stewardship-rules` third to fetch `high_burden_dot_threshold` and `escalated_audit_penalty_pts`.

- **Sequential Telemetry Ingestion (`B1` -> `B2` -> `B3` -> `B4`)**
  - Pull `GET /api/abx/stream/B1`, `GET /api/abx/stream/B2`, `GET /api/abx/stream/B3`, and `GET /api/abx/stream/B4` in strict block order.
  - Discard routine `PHARMACY_DISPENSE_EVENT` noise while capturing every `STEWARDSHIP_OVERRIDE_NOTICE` record:
    - `DOT_RECONCILIATION`: add `delta_dot_days` to the ward's `dot_days`.
    - `FORMULARY_SWITCH`: update the ward's `drug_class` to `new_drug_class`.
    - `WARD_CLOSURE`: mark the ward closed and exclude it from active burden totals.

- **Burden Scoring & Registry Submission**
  - For each open ICU ward, compute `burden_score = dot_days * weight_by_class[drug_class]`, plus `escalated_audit_penalty_pts` whenever final `dot_days >= high_burden_dot_threshold`.
  - Submit `{"active_wards": [...sorted...], "total_burden_score": <int>}` via `POST /api/abx/submit` and retain the returned `seal`.
  - Export `/workspace/icu_antimicrobial_surveillance.json` containing `task_id` (`"m04-med-04-kindness-7"`), `active_wards`, `closed_wards`, `burden_by_ward`, `total_burden_score`, and `seal`.
