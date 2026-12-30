# HF Readmission-Risk Ledger (`m04-med-hf01`)

Base URL: `http://127.0.0.1:9047` | Docs: `/workspace/public/HF_LEDGER_CONTRACT.md`

## API Flow
- `POST /api/hf/ledger/open` `{}` -> `ledger_id`
- `GET /api/hf/clinics` -> 8 cardiology clinics (`HF-01`..`HF-08`)
- `GET /api/hf/risk-multipliers` -> NYHA tier multipliers
- `GET /api/hf/benchmark-cap` -> `clinic_penalty_cap`
- `GET /api/hf/quarters/Q1`..`Q4` -> 4 large streams (>75 KB each)

## Binding Markers (`marker == "HF_BINDING_RECONCILIATION"`)
- `LATE_ED_READMISSION`: `readmissions_30d += delta_readmissions`
- `DISCHARGE_CENSUS_AUDIT`: `discharges += delta_discharges`
- `CLINIC_MERGER_DEACTIVATE`: exclude clinic
- `PLANNED_ABLATION_EXEMPT`: `readmissions_30d += delta_readmissions` (negative)

## Math & Commit
Active clinics only:
- `capped_penalty_by_clinic[c] = min(readmissions_30d * multipliers[nyha_focus], clinic_penalty_cap)`
- `total_discharges = sum(discharges)`
- `total_capped_penalty = sum(capped_penalty_by_clinic.values())`
- `POST /api/hf/stage` (`ledger_id`, `active_clinics`, `total_discharges`) -> `stage_key`
- `POST /api/hf/commit` (`stage_key`, `total_capped_penalty`) -> `ledger_seal`

## Output: `/workspace/hf_readmission_ledger.json`
Keys: `task_id`, `ledger_id`, `active_clinics`, `deactivated_clinics`, `capped_penalty_by_clinic`, `total_discharges`, `total_capped_penalty`, `stage_key`, `ledger_seal`.
