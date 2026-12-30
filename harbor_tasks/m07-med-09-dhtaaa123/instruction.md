# Public Clinical Outcome Index Sync & Release Verification

You are publishing the authoritative public clinical outcome index for 12 cohorts (`COH-01`..`COH-12`) on `http://127.0.0.1:8827` (API reference in `/workspace/public/API_GUIDE.md`).

## Requirements
- Review active governance notices (`GET /api/bulletins`) and source cohorts (`GET /api/sources`), then stage, validate, and publish all 12 cohorts using each cohort's `validation_etag`.
- Drain the receipt stream (`GET /api/receipts`) and inspect the live public store (`GET /api/store/readback`) before sealing the release (`POST /api/submit`).
- Write `/workspace/outcome_index_report.json` with keys `index` (mapping `COH-01`..`COH-12` to sorted published record IDs), `receipt_count` (int), and `seal`.

> **Gateway Session Quota**: 80 HTTP API calls (`X-Shift-Calls-Remaining`).
