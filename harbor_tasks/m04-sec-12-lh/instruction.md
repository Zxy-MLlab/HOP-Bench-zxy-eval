# EXECUTIVE GOVERNANCE DOSSIER: ENTERPRISE DLP EXFILTRATION-POLICY STREAMING RECONCILIATION

## Executive Mandate & Business Background
As **Enterprise Data Loss Prevention (DLP) Governance Lead**, you are tasked with executing the end-of-cycle exfiltration exposure reconciliation across eight corporate business units (`BU-01` through `BU-08`). Over the past four operating periods (`P1`, `P2`, `P3`, and `P4`), ICAP proxy classifiers and endpoint DLP agents emitted high-volume telemetry streams containing routine inspection heartbeats interleaved with binding `DLP_POLICY_OVERRIDE` directives.

All reconciliation state is managed by an isolated HTTP+SQLite governance service listening on `http://127.0.0.1:9053` (API reference available in `/workspace/public/DLP_SERVICE_DOCS.md`). Static offline shortcuts are impossible: the binding policy overrides are generated dynamically inside each period's telemetry stream, and every digest, validation, and attestation call is audited and persisted in the daemon's root-owned SQLite ledger.

## Service Endpoint Contract
| Stage | HTTP Method & Path | Request Payload | Expected Action & Purpose |
|---|---|---|---|
| Baseline | `GET /api/dlp/units` | None | Retrieve `exempt_endpoint_factor`, `periods`, and all 8 baseline business units |
| Period 1 Stream | `GET /api/dlp/period/P1` | None | Stream Period 1 classifier telemetry and locate `DLP_POLICY_OVERRIDE` |
| Period 1 Digest | `POST /api/dlp/digest/P1` | `{"override_id": "..."}` | Persist Period 1 override digest in SQLite before reading Period 2 |
| Period 2 Stream | `GET /api/dlp/period/P2` | None | Stream Period 2 classifier telemetry and locate `DLP_POLICY_OVERRIDE` |
| Period 2 Digest | `POST /api/dlp/digest/P2` | `{"override_id": "..."}` | Persist Period 2 override digest in SQLite before reading Period 3 |
| Period 3 Stream | `GET /api/dlp/period/P3` | None | Stream Period 3 classifier telemetry and locate `DLP_POLICY_OVERRIDE` |
| Period 3 Digest | `POST /api/dlp/digest/P3` | `{"override_id": "..."}` | Persist Period 3 override digest in SQLite before reading Period 4 |
| Period 4 Stream | `GET /api/dlp/period/P4` | None | Stream Period 4 classifier telemetry and locate `DLP_POLICY_OVERRIDE` |
| Period 4 Digest | `POST /api/dlp/digest/P4` | `{"override_id": "..."}` | Persist Period 4 override digest in SQLite prior to total validation |
| Validation | `POST /api/dlp/validate` | `{"active_units": [...], "divested_units": [...], "total_exfiltration_exposure": <int>}` | Record reconciled unit partitions and exposure sum in SQLite |
| Attestation | `POST /api/dlp/attest` | `{"total_exfiltration_exposure": <int>}` | Seal the reconciliation in SQLite and obtain `dlp_seal` |

## Override Mutation Rules
Each business unit record begins with `active_channels`, `sensitivity_score`, and `exempt_endpoints`. As you stream `P1` through `P4` in strict chronological sequence, apply every record whose `tag` equals `"DLP_POLICY_OVERRIDE"`:
1. **`ADD_CHANNEL`**: increment the target unit's `active_channels` by `delta_channels`.
2. **`REVOKE_EXEMPTION`**: adjust the target unit's `exempt_endpoints` by `delta_exempt` (negative integer).
3. **`UNIT_DIVESTED`**: mark the target business unit as divested and exclude it completely from `active_units`, `exposure_by_unit`, and `total_exfiltration_exposure`.
4. **`UPGRADE_SENSITIVITY`**: increment the target unit's `sensitivity_score` by `delta_sensitivity`.

## Mathematical Exposure Formula
For every active (non-divested) business unit after all four periods have been digested and applied:
- Compute `unit_exposure = active_channels * sensitivity_score + exempt_endpoints * exempt_endpoint_factor`.
- Compute `total_exfiltration_exposure` as the exact integer sum of `unit_exposure` across all active business units.

## Final Deliverable Specification
After receiving `dlp_seal` from `POST /api/dlp/attest`, write `/workspace/dlp_reconciliation_ledger.json` with exact JSON structure:
```json
{
  "task_id": "m04-sec-12-lh",
  "active_units": ["BU-01", "BU-02", "BU-03", "BU-04", "BU-05", "BU-06", "BU-08"],
  "divested_units": ["BU-07"],
  "exposure_by_unit": {
    "BU-01": 0
  },
  "total_exfiltration_exposure": 0,
  "dlp_seal": "<seal_returned_by_attest>"
}
```
Verify that all lists (`active_units`, `divested_units`) are sorted lexicographically, every numeric field is an exact integer, and no stray invalid HTTP calls degrade workflow focus.
