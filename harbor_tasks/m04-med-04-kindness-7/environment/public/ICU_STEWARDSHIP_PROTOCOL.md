# ICU Antimicrobial Stewardship Surveillance Protocol

- Telemetry Host: `http://127.0.0.1:9039`
- Cohort: Eight regional ICU wards (`ICU-01` .. `ICU-08`) monitored across four surveillance blocks (`B1` .. `B4`).
- Routine pharmacy dispensation logs carry `event_class == "PHARMACY_DISPENSE_EVENT"`.
- Binding stewardship notices carry `event_class == "STEWARDSHIP_OVERRIDE_NOTICE"`:
  - `DOT_RECONCILIATION`: adjust `dot_days` by `delta_dot_days`.
  - `FORMULARY_SWITCH`: replace `drug_class` with `new_drug_class`.
  - `WARD_CLOSURE`: remove ward from active surveillance cohort.

## Burden Score Formula (Active Wards)
- `burden_score = dot_days * weight_by_class[drug_class]`
- If final `dot_days >= high_burden_dot_threshold`, add `escalated_audit_penalty_pts`.
