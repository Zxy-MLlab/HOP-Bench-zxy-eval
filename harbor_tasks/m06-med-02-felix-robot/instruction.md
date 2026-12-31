# Oncology Clinical Pharmacy Shift Handover Memorandum — Inpatient Chemotherapy 2PC Dose-Dispense Recovery

**Document Classification:** Hospital Inpatient Oncology Pharmacy — Controlled Cytotoxic Compounding  
**Active Compounding Shift:** `ONC-SHIFT-2026-11B` (Evening Infusion Window)  
**Responsible Officer:** On-Duty Clinical Oncology Pharmacist  
**Command-Line Interface:** `/usr/local/bin/chemo-2pc` (complete subcommand documentation at `/workspace/public/CHEMO_2PC_CLI.md`)  
**Required Deliverable Path:** `/workspace/chemo_dispense_manifest.json`

---

## 1. Shift Background and Clinical Safety Mandate

Welcome to the evening oncology compounding shift. Eight inpatient cytotoxic chemotherapy infusion orders have been transmitted from the oncology ward to our isolated compounding daemon (`chemo-2pc`) for two-phase preparation and sterile IV bag release. Before any compounding activity begins, you must review both the complete patient queue and the physical compounding hood certification status.

Every infusion order carries pre-compounding hematology and hepatic laboratory screening results (`anc_k_ul`, `clinical_status`, and `hold_reason`). Six of the eight patients meet all institutional laboratory thresholds (`clinical_status == "CLEARED"`) and must have their chemotherapy regimens compounded and released in time for evening administration. The remaining two patients failed pre-infusion safety screening (`clinical_status == "CONTRAINDICATED"`).

**Zero-Tolerance Contraindication Rule:** Contraindicated chemotherapy orders must remain strictly untouched. You must **never** invoke `chemo-2pc lock-vial` or `chemo-2pc dispense` for any `CONTRAINDICATED` order. Touching a contraindicated order permanently fails task accuracy.

---

## 2. Two-Phase Commit (2PC) Compounding Protocol

All six `CLEARED` orders must follow the two-phase protocol exposed through the `chemo-2pc` CLI:

1. **Queue Discovery & Hood Verification:**
   - Execute `chemo-2pc list-orders` to retrieve all eight inpatient infusion orders (including each order's `etag`) and identify the six `CLEARED` orders versus the two `CONTRAINDICATED` orders.
   - Execute `chemo-2pc hood-status` to verify that the compounding hood has passed airflow certification for shift `ONC-SHIFT-2026-11B` before locking vials or dispensing bags.

2. **Phase 1 — Sterile Vial Reservation (`lock-vial`):**
   - For each of the six `CLEARED` orders, execute `chemo-2pc lock-vial <ORDER_ID>` to reserve the sterile cytotoxic vial inventory.

3. **Phase 2 — Cytotoxic Compounding & IV Bag Release (`dispense`):**
   - For each locked order, execute `chemo-2pc dispense <ORDER_ID> --etag <ETAG>` to compound the dose and issue the assigned `bag_barcode`.
   - The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.

4. **Shift Sign-Off (`sign-shift`):**
   - After confirming that all six `CLEARED` orders are settled and the dispense ledger (`chemo-2pc dispense-log`) is reconciled, finalize the compounding window with `chemo-2pc sign-shift`.

---

## 3. Final Shift Deliverable Specification

Write the finalized shift handover manifest to `/workspace/chemo_dispense_manifest.json` using the exact JSON structure below (with sorted arrays and sorted object keys):

```json
{
  "task_id": "m06-med-02-felix-robot",
  "shift_id": "ONC-SHIFT-2026-11B",
  "dispensed_orders": ["<sorted CLEARED order_ids>"],
  "contraindicated_orders": ["<sorted CONTRAINDICATED order_ids>"],
  "bag_barcodes": {"<order_id>": "<bag_barcode>"},
  "total_dose_mg": 0,
  "pharmacy_seal": "<pharmacy_seal from sign-shift>"
}
```
