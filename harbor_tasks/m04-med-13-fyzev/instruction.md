MEDICAL PHYSICS QUALITY ASSURANCE MEMORANDUM
TO: Diagnostic Imaging Informatics Specialist
FROM: Chief Medical Physicist, Radiation Safety Committee
CASE: m04-med-13-fyzev (ACR Dose Index Registry — Quarterly Submission)

Background
Our hospital network operates eight high-utilization CT and 3-Tesla MRI suites (`RAD-01` through `RAD-08`). Before transmitting our quarterly Dose Reference Level (DRL) compliance package to the American College of Radiology, you must reconcile baseline exam counts and excess Dose-Length Product (DLP) events against four high-volume DICOM RDSR telemetry archives served locally on `http://127.0.0.1:9045` (complete endpoint reference lives in `/workspace/public/RAD_DOSE_API.md`).

Step-by-Step Reconciliation Narrative
Start by opening a formal registry session via `POST /api/rad/session/open` with an empty JSON object `{}` and record the returned `session_id`. Immediately afterward, retrieve the baseline suite roster from `GET /api/rad/suites` and the ACR modality weighting schedule from `GET /api/rad/modality-limits` (covering `CT_HEAD`, `CT_CHEST`, `CT_ABDOMEN`, and `MRI_3T`).

Once baselines are loaded, sequentially ingest all four radiation-dose telemetry windows (`GET /api/rad/windows/W1`, `W2`, `W3`, and `W4`). Each window streams well over seventy-five kilobytes of routine phantom and acquisition telemetry; inspect every element carefully and isolate records tagged with `"directive_type": "ACR_BINDING_DOSE_EVENT"`. Apply each binding directive to the corresponding suite:
- A `PHANTOM_DRIFT_SURGE` directive increases `excess_dlp_events` by `delta_excess_events`.
- An `EXAM_LOG_BACKFILL` directive increases `exam_count` by `delta_exams`.
- A `SUITE_CALIBRATION_LOCKOUT` directive places that suite into lockout and excludes it from the active filing set.
- An `ARTIFACT_FALSE_POSITIVE` directive adjusts `excess_dlp_events` downward by `delta_excess_events` (negative integer).

Scoring, Staging, and Sealing
Restrict final calculations to active (non-locked-out) suites. For each active suite, compute its weighted risk score as `excess_dlp_events * weights[modality]`. Sum active `exam_count` figures into `total_exams` and sum the per-suite risk scores into `total_dose_risk_index`.

Submit the staged rollup to `POST /api/rad/stage` (`{"session_id": ..., "active_suites": [...], "total_exams": ...}`) to acquire `stage_ticket`, then complete registry sealing via `POST /api/rad/seal` (`{"stage_ticket": ..., "total_dose_risk_index": ...}`) to obtain `registry_seal`.

Final Archive File
Persist `/workspace/radiology_dose_archive.json` with the exact keys: `task_id`, `session_id`, `active_suites` (sorted), `locked_out_suites` (sorted), `dose_risk_index_by_suite`, `total_exams`, `total_dose_risk_index`, `stage_ticket`, and `registry_seal`.
