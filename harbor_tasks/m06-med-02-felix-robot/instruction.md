# Oncology Clinical Pharmacy Shift Handover Memorandum — Robotic Chemotherapy 2PC Compounding & Crash Recovery

**Document Classification:** Hospital Inpatient Oncology Pharmacy — Automated Cytotoxic Compounding  
**Active Compounding Shift:** `ONC-SHIFT-2026-11B` (Evening Infusion Window)  
**Responsible Officer:** On-Duty Clinical Oncology Pharmacist  
**Command-Line Interface:** `/usr/local/bin/chemo-2pc` (full CLI reference at `/workspace/public/CHEMO_2PC_CLI.md`)  
**Required Deliverable Path:** `/workspace/chemo_dispense_manifest.json`

---

## 1. Shift Background and Clinical Safety Mandate

Welcome to the evening oncology compounding shift. Eight inpatient cytotoxic chemotherapy infusion orders have been transmitted from the oncology ward to the automated robotic compounding daemon (`chemo-2pc`) for two-phase preparation and sterile IV bag release. Before locking vials or dispensing doses, you must inspect both the live order queue and the laminar-flow compounding hood certification status.

Every infusion order includes pre-compounding hematology and hepatic screening data (`anc_k_ul`, `clinical_status`, and `hold_reason`). Six orders are `CLEARED` and must be compounded and released for evening administration. Two orders are `CONTRAINDICATED`.

**Zero-Tolerance Contraindication Rule:** Contraindicated orders must remain strictly untouched. You must **never** invoke `chemo-2pc lock-vial` or `chemo-2pc dispense` for any `CONTRAINDICATED` order. Touching a contraindicated order permanently fails task accuracy.

---

## 2. Two-Phase Commit (2PC) Compounding & Runtime Fault Recovery Protocol

Operate through the official `/usr/local/bin/chemo-2pc` CLI (see `/workspace/public/CHEMO_2PC_CLI.md` for all subcommands and exit codes):

1. **Queue Discovery & Hood Verification:**
   - Run `chemo-2pc list-orders` to inspect all eight orders (`order_id`, `dose_mg`, `clinical_status`, `etag`).
   - Run `chemo-2pc hood-status` to verify hood certification for shift `ONC-SHIFT-2026-11B` before Phase 1.

2. **Phase 1 — Sterile Vial Reservation (`lock-vial`):**
   - For each `CLEARED` order, run `chemo-2pc lock-vial <ORDER_ID>`.

3. **Phase 2 — Robotic Compounding & IV Bag Release (`dispense`):**
   - For each locked order, run `chemo-2pc dispense <ORDER_ID> --etag <ETAG> --dose-mg <DOSE_MG>`.
   - The robotic compounding node may experience transient worker crashes, mid-cycle crashes leaving corrupted intermediate drafts, stale chamber locks from crashed prior workers, post-commit telemetry drops, or concurrent oncologist dose revisions (`HTTP 409`).
   - **Observe & Diagnose Before Retrying:** Whenever `chemo-2pc` exits non-zero, inspect objective runtime telemetry via `chemo-2pc worker-health` and/or `chemo-2pc incident <ORDER_ID>` (and refresh `chemo-2pc list-orders` on version conflicts) to determine the exact corrective action documented in `/workspace/public/CHEMO_2PC_CLI.md`.
   - **Silent-Commit Audit Mode:** The daemon operates in silent-commit audit mode. Blindly retrying an already-dispensed bag, dispensing without rolling back a corrupted intermediate draft, submitting a stale `--dose-mg` after a concurrent oncologist revision, or closing the shift without a final `chemo-2pc dispense-log` reconciliation will be silently accepted with `200 OK` and permanently fail the clinical audit.

4. **Reconciliation & Shift Sign-Off (`dispense-log` -> `sign-shift`):**
   - After all six `CLEARED` orders are settled and no corrupted drafts remain, run `chemo-2pc dispense-log` to reconcile the persisted bag barcodes and final compounded doses, then finalize the shift with `chemo-2pc sign-shift`.

---

## 3. Final Shift Deliverable Specification

Write the finalized shift handover manifest to `/workspace/chemo_dispense_manifest.json` using the exact JSON structure below (sorted arrays and sorted object keys, reflecting the **final authoritative dispensed doses** after any oncologist revisions):

```json
{
  "task_id": "m06-med-02-felix-robot",
  "shift_id": "ONC-SHIFT-2026-11B",
  "dispensed_orders": ["<sorted CLEARED order_ids>"],
  "contraindicated_orders": ["<sorted CONTRAINDICATED order_ids>"],
  "bag_barcodes": {"<order_id>": "<bag_barcode>"},
  "dispensed_doses_mg": {"<order_id>": 0},
  "total_dose_mg": 0,
  "pharmacy_seal": "<pharmacy_seal from sign-shift>"
}
```
