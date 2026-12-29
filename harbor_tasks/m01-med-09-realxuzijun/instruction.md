# Protocol ONC-PH3-2026-09 — Accrual Screening Convergence

Target service: `http://127.0.0.1:9009` (docs: `/workspace/public/TRIAL_ENROLLMENT_MANUAL.md`).

```yaml
protocol: ONC-PH3-2026-09
cohorts: [COH-01, COH-02, COH-03, COH-04, COH-05, COH-06, COH-07, COH-08]
target_accrual: 48
gated_rounds: 3
max_http_calls: 40
deliverable: /workspace/trial_enrollment_convergence.json
```

## Phase A — Initialize
Query `GET /api/trial/protocol` and `GET /api/trial/cohorts` before mutating cohort state.

## Phase B — Biomarker Cascade Cycle
Iterate until `POST /api/trial/advance-round` emits `"converged": true`:
1. `GET /api/trial/screen-fails`
2. `POST /api/trial/record-screen-fail` (`{"fail_id": "..."}`)
3. `POST /api/trial/cascade-slot` (`{"fail_id": "...", "to_cohort": "<standby_target>"}`)
4. `POST /api/trial/advance-round` (`{}`)

New central-lab exclusions unlock strictly upon round advancement; early exit prior to convergence invalidates the solution.

## Phase C — Freeze & Export
1. Verify `"ready_to_lock": true` via `GET /api/trial/convergence-check`.
2. Seal accrual via `POST /api/trial/lock-enrollment` (`{}`).
3. Save the exact JSON response (`protocol_id`, `rounds_completed`, `total_slots`, `cascades_executed`, `final_cohorts`, `converged`, `enrollment_digest`) to `/workspace/trial_enrollment_convergence.json`.
