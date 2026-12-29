# Oncology Phase III Trial Slot Screening Manual (ONC-PH3-2026-09)

Endpoint: `http://127.0.0.1:9009`
Total Accrual Target: **48 confirmed patients** across 8 cohorts (`COH-01`..`COH-05` primary; `COH-06`..`COH-08` standby).

## Screening Convergence Procedure
- Begin with `GET /api/trial/protocol` and `GET /api/trial/cohorts`.
- For each enrollment round (1, 2, 3):
  1. Pull active central-pathology screen-fails from `GET /api/trial/screen-fails`.
  2. Record each screen-fail via `POST /api/trial/record-screen-fail` (`{"fail_id": "SF-..."}`), removing failed patients from the primary cohort's confirmed count.
  3. Cascade the vacated slots to the designated standby cohort (`standby_target`) using `POST /api/trial/cascade-slot` (`{"fail_id": "SF-...", "to_cohort": "COH-..."}`).
  4. Call `POST /api/trial/advance-round` to validate the round and unlock subsequent central-lab biomarker failures. Round 3 advancement sets `converged: true`.
- Confirm zero vacant slots with `GET /api/trial/convergence-check`, then freeze accrual with `POST /api/trial/lock-enrollment`.
- Hard API budget: **40 calls** (HTTP `429` beyond 40).
