# SOC Threat-Intel Shift Handoff — IOC Feed 2PC Ingestion Recovery

- **Cluster:** `SOC-SIEM-PROD-03`
- **Ingestion Cycle:** `CYCLE-2026-12-28`
- **API Base:** `http://127.0.0.1:9030`
- **Documentation:** `/workspace/public/SIEM_IOC_API.md`
- **Deliverable:** `/workspace/siem_ioc_ingestion_report.json`

## Background & Triage Policy
Eight external threat-intelligence indicator bundles arrived during the overnight collection window. Six bundles passed dual-source analyst corroboration and are labeled `VERIFIED_HIGH`. The remaining two bundles are labeled `UNCORROBORATED_LOW` because they originated from unvetted OSINT paste dumps with low confidence scores. Under SOC change-control policy, you must never stage or commit any `UNCORROBORATED_LOW` bundle — attempting to ingest either one triggers an ineligible-action violation and immediately zeroes `task_accuracy`.

## Required Workflow
First, gather all four pre-ingestion diagnostics before mutating any state:
1. Query `GET /api/ioc/bundles` to retrieve the 8 bundles and separate `VERIFIED_HIGH` from `UNCORROBORATED_LOW`.
2. Query `GET /api/ioc/confidence-policy` to confirm the minimum corroboration tier.
3. Query `GET /api/ioc/siem-quota` to verify indicator headroom on the production cluster.
4. Query `GET /api/ioc/rule-syntax` to confirm YARA and Sigma parser compatibility.

Second, execute two-phase ingestion for the six `VERIFIED_HIGH` bundles only:
1. **Stage Phase:** Call `POST /api/ioc/stage` with `{"bundle_id": "<BUNDLE_ID>"}` for every `VERIFIED_HIGH` bundle.
2. **Commit Phase:** Call `POST /api/ioc/commit` with `{"bundle_id": "<BUNDLE_ID>"}` for every staged bundle.

## Fault Recovery FAQ
- **What if `/api/ioc/commit` returns HTTP `503` with `"fault_mode": "fault_pre_commit"` and `"committed": false`?**
  The SIEM indexer rejected the write before anything was written to SQLite. It is safe and required to retry `POST /api/ioc/commit` for that `bundle_id`.
- **What if `/api/ioc/commit` returns HTTP `504` with `"fault_mode": "fault_post_commit"`?**
  The commit already persisted in SQLite before the upstream gateway timed out. Do **not** blindly retry `POST /api/ioc/commit`, because a duplicate commit returns HTTP `409` and fails verification (`task_accuracy = 0.0`). Instead, query `GET /api/ioc/ingest-ledger` to recover the persisted `ingestion_id`.

## Activation & Final Report
Once all six `VERIFIED_HIGH` bundles are committed, activate the ruleset with `POST /api/ioc/activate-ruleset` (body `{}`). Then write `/workspace/siem_ioc_ingestion_report.json` with exact fields:
- `task_id`: `"m06-sec-17-fyzev"`
- `siem_cluster`: `"SOC-SIEM-PROD-03"`
- `ingested_bundles`: sorted list of the 6 ingested `bundle_id` strings
- `quarantined_low_confidence`: sorted list of the 2 `UNCORROBORATED_LOW` `bundle_id` strings
- `ingestion_ids`: object mapping each ingested `bundle_id` to its `ingestion_id`
- `total_indicators_active`: integer total returned by `/api/ioc/activate-ruleset`
- `ruleset_checkpoint`: checkpoint string returned by `/api/ioc/activate-ruleset`
