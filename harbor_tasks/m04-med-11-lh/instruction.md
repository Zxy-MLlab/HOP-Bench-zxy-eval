**MEMORANDUM — HOSPITAL EPIDEMIOLOGY & INFECTION PREVENTION**
**TO:** Surgical Quality Informatics Analyst
**FROM:** Director of Infection Control
**SUBJECT:** Q4 NHSN Surgical Site Infection (SSI) Streaming Reconciliation (`m04-med-11-lh`)

Our quarterly NHSN surgical site infection filing requires pulling baseline counts from the local surveillance HTTP service (`http://127.0.0.1:9043`, schema in `/workspace/public/SSI_SURVEILLANCE_API.md`) and reconciling all four streamed post-operative adjudication cohorts (`C1`, `C2`, `C3`, `C4`). Because each cohort stream exceeds 75 KB of routine chart reviews, make sure you extract and preserve every `NHSN_BINDING_ADJUDICATION` entry before moving on.

### Required Reconciliation Steps
First, open the filing window with `POST /api/ssi/window/open` (`{}`) so you have a valid `window_id`. Next, query `GET /api/ssi/departments` for the 8 surgical services and `GET /api/ssi/risk-weights` for the `LOW`/`MOD`/`HIGH` tier multipliers.

After loading the baselines, stream `GET /api/ssi/cohorts/C1` through `C4` and apply each binding adjudication:
- `LATE_CULTURE_CONFIRMED` increments `observed_ssi` by `delta_ssi`.
- `CASE_VOLUME_REVISED` increments `procedures` by `delta_procedures`.
- `DUPLICATE_CASE_RETRACT` adjusts `observed_ssi` by `delta_ssi` (negative).
- `WARD_DIVERSION_SUSPEND` removes that department from the active NHSN reporting roster.

For every active department, calculate `weighted_burden = observed_ssi * weights[risk_tier]`. Sum active `procedures` into `total_procedures` and active `weighted_burden` values into `total_weighted_burden`.

Stage the active roster and procedure sum via `POST /api/ssi/stage` with `{"window_id": ..., "active_departments": [...], "total_procedures": ...}` to obtain `stage_token`, then commit via `POST /api/ssi/commit` with `{"stage_token": ..., "total_weighted_burden": ...}` to receive `seal`.

### Final Ledger Artifact
Save `/workspace/ssi_surveillance_ledger.json` with exact keys:
`task_id`, `window_id`, `active_departments` (sorted), `suspended_departments` (sorted), `weighted_burden_by_dept`, `total_procedures`, `total_weighted_burden`, `stage_token`, and `seal`.
