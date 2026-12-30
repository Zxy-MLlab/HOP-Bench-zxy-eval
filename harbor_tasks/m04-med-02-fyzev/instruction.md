# Multi-Center Oncology Trial — 4-Quarter Pharmacovigilance Streaming Audit

You are the **Biostatistics Safety Officer** reconciling annual active dosing exposure (`patients * dose_mg`) across 8 oncology trial cohorts at `http://127.0.0.1:8966` (`/workspace/public/ONCOLOGY_PV_API.md`).

## Audit Steps
1. Pull baseline cohorts (`GET /api/trial/cohorts`).
2. Read all four quarterly monitoring streams (`GET /api/trial/stream/Q1` through `Q4`). Apply every `BINDING_PROTOCOL` ruling (`DOSE_REDUCE`, `ENROLL_EXPAND`, `SAE_HALT`).
3. For each active (non-halted) cohort, compute `patients * dose_mg`. Submit `POST /api/trial/attest` with `active_cohorts` (sorted) and `total_exposure_mg` (integer sum), then save `/workspace/oncology_exposure_audit.json` with keys `task_id`, `active_cohorts` (sorted), `halted_cohorts` (sorted), `exposure_by_cohort` (dict), `total_exposure_mg` (integer), and `seal`.
