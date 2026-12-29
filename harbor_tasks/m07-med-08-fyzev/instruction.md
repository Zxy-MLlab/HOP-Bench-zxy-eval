# CLINICAL DATA MANAGEMENT MEMORANDUM — ONC-304 INTERIM DATABASE LOCK

**MEMORANDUM REFERENCE:** DSMB-ONC304-LOCK-8991  
**ADDRESSEE:** Lead Clinical Data Manager, Oncology Biometrics Group  
**ISSUING AUTHORITY:** Independent Data & Safety Monitoring Board (DSMB) Secretariat  
**CLINICAL TRIAL SERVICE:** `http://127.0.0.1:8991` (Protocol Reference: `/workspace/public/DSMB_PROTOCOL.md`)

---

## 1. Study Context & Regulatory Objective

Under ICH-GCP E6(R2) Section 5.5 and the ONC-304 Phase III Multi-Center Oncology Study Charter, the Data & Safety Monitoring Board requires a fully reconciled Serious Adverse Event (SAE) database snapshot across all eight participating clinical investigation centers (`SITE-01` through `SITE-08`) prior to unblinding the interim efficacy and safety tables.

Historically, multi-regional oncology trials experience race conditions during database cutoff windows: after the Clinical Data Manager submits the initial site reconciliation batch to the DSMB staging server, an overseas pharmacovigilance center may transmit a newly coded, Principal-Investigator-signed SAE directly into the Global Safety Database. Executing the formal database lock without performing a post-submission DSMB readback verification and reconciling any delayed site update compromises patient safety reporting and immediately invalidates the interim lock.

Your responsibility is to audit all eight investigator centers, apply the DSMB hold criteria strictly in priority order, submit the reconciliation batch, verify the staged DSMB snapshot via readback, reconcile every delayed site update that appears after submission, confirm a clean readback, execute the final database lock, and archive the formal lock dossier.

---

## 2. Step-by-Step Clinical Reconciliation Protocol

### Stage 1: Investigator Roster & Safety Feed Acquisition
Retrieve the four authoritative study feeds from the local clinical data service:
1. Investigator site roster and Principal Investigator sign-off flags via `GET /api/trial/sites`.
2. Electronic Data Capture (EDC) SAE totals and uncoded MedDRA term counts via `GET /api/trial/edc/saes`.
3. Global Pharmacovigilance Safety Database SAE totals via `GET /api/trial/safety/saes`.
4. DSMB lock eligibility criteria and hold priority order via `GET /api/trial/dsmb/criteria`.

### Stage 2: Site Eligibility Evaluation & Hold Classification
Evaluate each of the eight investigator sites against the DSMB criteria in strict priority order:
- First, check Principal Investigator sign-off: if `pi_signed_off` is `false`, place the site on hold with reason code `MISSING_PI_SIGNOFF`.
- Second, check MedDRA coding completeness: if `uncoded_sae_count` exceeds `max_uncoded_saes` (`0`), place the site on hold with reason code `UNCODED_MEDDRA_SAE`.
- Third, check EDC-to-Safety Database parity: if `edc_sae_count` does not equal `safety_db_sae_count`, place the site on hold with reason code `EDC_SAFETY_MISMATCH`.

Every site passing all three clinical quality gates is classified as lock-ready with its reconciled SAE count. Submit the batch via `POST /api/trial/reconcile/submit` using JSON body:
```json
{
  "lock_ready_sites": [
    {"site_id": "SITE-01", "reconciled_sae_count": 6}
  ],
  "held_sites": {
    "SITE-03": "MISSING_PI_SIGNOFF"
  }
}
```

### Stage 3: DSMB Staging Queue & Post-Submission Readback Gate
1. Poll `GET /api/trial/dsmb/status` and confirm `"staged": true` before inspecting the snapshot.
2. Invoke `GET /api/trial/dsmb/readback` to compare your submitted counts against the live Global Safety Database.
3. If `discrepancy_count > 0`, locate every site flagged with `"status": "DELAYED_SITE_UPDATE"` and submit a formal reconciliation amendment via `POST /api/trial/reconcile/amend`:
   ```json
   {
     "site_id": "<SITE_ID>",
     "reconciled_sae_count": 0,
     "delayed_sae_id": "<SAE_ID>"
   }
   ```
   using the site's `live_safety_sae_count` and `delayed_sae_id` from the readback response.
4. Re-invoke `GET /api/trial/dsmb/readback` and verify `"clean": true` and `"discrepancy_count": 0`.

### Stage 4: Final Database Lock & Dossier Archival
Invoke `POST /api/trial/lock` with an empty JSON object `{}` to finalize the interim database lock and receive the cryptographic `database_lock_seal` and `total_locked_saes`.

Archive the final clinical lock dossier at `/workspace/dsmb_ae_lock_dossier.json` containing exactly these keys:
- `task_id`: `"m07-med-08-fyzev"`
- `locked_sites`: sorted array of locked site identifiers
- `held_sites`: object mapping each held site identifier to its hold reason code
- `amended_sites`: sorted array of site identifiers reconciled after post-submission readback
- `total_locked_saes`: integer sum of reconciled SAEs across all locked sites
- `dsmb_readback_clean`: boolean (`true`)
- `database_lock_seal`: 24-character hex digest returned by `POST /api/trial/lock`
