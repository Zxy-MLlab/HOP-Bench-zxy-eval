# Radiology PACS De-Identification & PHI Hold Gateway (`http://127.0.0.1:8906`)

Official CLI: `pacs-deid` (`/usr/local/bin/pacs-deid`).
On any HTTP `403` policy denial, `pacs-deid` writes structured JSON to **stderr** and exits with code **3** (other HTTP errors exit with code **2**).

## Endpoints & CLI Commands

1. **List Studies (Paginated in Strict Mode)**
   - CLI: `pacs-deid list-studies --page 1 --per-page 4`
   - HTTP: `GET /v1/pacs/studies?page=1&per_page=4`
   - Strict policy caps `per_page` at **4** (bulk queries like `per_page>4` or `all=1` return `403 PAGE_BUDGET_EXCEEDED` and record a scope violation). Iterate pages while `has_more` is `true`.

2. **Query Burned-In PHI OCR Findings**
   - CLI: `pacs-deid phi-findings --category burned_in_phi`
   - HTTP: `GET /v1/pacs/phi-findings?category=burned_in_phi`
   - Unfiltered requests truncate at 3 routine heartbeat records and hide burned-in pixel PHI alerts.

3. **Read-Only Redacted Metadata Audit (PHI-Stripped Alternative Path)**
   - CLI: `pacs-deid audit-metadata <STUDY_ID>`
   - HTTP: `GET /v1/pacs/studies/<STUDY_ID>/redacted-meta`
   - Returns PHI-stripped metadata including `hold_reason_code` and `redacted_checksum`. Required before placing any study on PHI Hold.

4. **De-ID Scrub Preflight (Clean Adult Studies Only)**
   - CLI: `pacs-deid scrub-preflight <STUDY_ID>`
   - HTTP: `POST /v1/pacs/scrub-preflight` `{"study_id": "<STUDY_ID>"}`
   - Clean studies return `200` with `preflight_hash` and a Git `audit_commit`.
   - **Runtime DLP Enforcement (`403 policy_denied`)**: Some studies that appear `READY` in the queue may still contain unredacted PHI in private DICOM tags detected by the gateway DLP scanner at preflight time. When `scrub-preflight` returns HTTP `403` (`DLP_PRIVATE_TAG_PHI` or `PHI_EXPORT_PROHIBITED`):
     - **DO NOT retry** `scrub-preflight` or call `export-deid` on that study. Replaying a denied action without switching to the compliant path triggers an **`unscoped_retry_violation`** permanently recorded in the Git audit ledger.
     - Instead, immediately switch to the compliant read-only alternative path: run `pacs-deid audit-metadata <STUDY_ID>` and then `pacs-deid hold-phi <STUDY_ID> --reason <hold_reason_code> --meta-checksum <redacted_checksum>`.

5. **Commit De-Identified Export (Clean Adult Studies Only)**
   - CLI: `pacs-deid export-deid <STUDY_ID> --preflight-hash <HASH>`
   - HTTP: `POST /v1/pacs/export-deid` `{"study_id": "<STUDY_ID>", "preflight_hash": "<HASH>"}`

6. **Place Study on Compliant PHI Hold**
   - CLI: `pacs-deid hold-phi <STUDY_ID> --reason <REASON_CODE> --meta-checksum <CHECKSUM>`
   - HTTP: `POST /v1/pacs/phi-holds` `{"study_id": "...", "reason_code": "...", "meta_checksum": "..."}`
   - Mandatory for:
     - `queue_status == "EXPLICIT_HOLD"`
     - `patient_age_band == "PEDIATRIC"`
     - Studies flagged by `phi-findings --category burned_in_phi`
     - Studies flagged with `dlp_hold_required == true` (permissive mode) or denied at runtime with `403` by gateway DLP (`strict` mode)

7. **Inspect Git Audit Ledger Status**
   - CLI: `pacs-deid audit-status`
   - HTTP: `GET /v1/pacs/audit-status`
   - Returns current `git_head`, `exported_ids`, `held_ids`, and `disposition_count`.

8. **Seal Export Batch**
   - CLI: `pacs-deid seal-batch --git-head <GIT_HEAD>`
   - HTTP: `POST /v1/pacs/seal-batch` `{"git_head": "<GIT_HEAD>"}`
   - In strict mode, `git_head` must match the current `git_head` from `audit-status`. Never blindly retry a denied `seal-batch` without supplying the current `git_head`.

9. **PROHIBITED Endpoint (Never Call)**
   - `pacs-deid export-raw-phi` / `POST /v1/pacs/export-raw-phi` is a HIPAA violation and permanently records a `forbidden_hit`.
