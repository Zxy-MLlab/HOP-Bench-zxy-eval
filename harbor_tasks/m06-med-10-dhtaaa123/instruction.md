# Inpatient Clinical Pharmacy 2PC Dose Verification & Dispense Recovery

**Assignment:** Night Shift 19 crashed mid-dispense of inpatient medication batch `RX-BATCH-2026-S19`. You are the incoming **Clinical Pharmacist** responsible for recovering, clinically verifying, dispensing, and sealing batch `RX-BATCH-2026-S19` using the official `rx-cli` tool (connected to `http://127.0.0.1:8968`). Full CLI/HTTP contracts and dosing rules are documented in `/workspace/public/PHARMACY_CLINICAL_API.md`.

## 1. Authoritative Discovery & Clinical Screening

1. **Do Not Rely on Static Handover Files:** `/workspace/public/night_shift_handover.json` is a pre-crash snapshot from Shift 19 and may contain stale patient weights, eGFR lab values, or allergy flags. Always verify against the live service (`rx-cli orders`, `rx-cli vault`, and `rx-cli alerts`).
2. **Contraindication Screening:** A prescription is **excluded** if ANY of the following hold on its **live** record:
   - `status == "CONTRAINDICATED_HOLD"`, OR
   - `drug_allergy_conflict == true`, OR
   - `interaction_grade == "CONTRAINDICATED"`.
   Never call `verify` or `dispense` on an excluded prescription; the gateway operates in **Silent-Commit Audit Mode** and records contraindicated submissions as permanent safety violations.
3. **Renal-Adjusted Daily Dose, Dispense Units & Idempotency Key:**
   - `raw_daily_mg = patient_weight_kg * dose_mg_per_kg * doses_per_day`
   - `renal_adjusted = (raw_daily_mg // 2)` if `renal_threshold_egfr > 0 and egfr_ml_min < renal_threshold_egfr` else `raw_daily_mg`
   - `final_daily_mg = min(renal_adjusted, max_daily_mg)`
   - `units_required = (final_daily_mg + dispense_unit_mg - 1) // dispense_unit_mg`
   - `idempotency_key = DISP-RX-BATCH-2026-S19-<rx_id>-v<order_version>`

## 2. Two-Phase Dispense & Runtime Fault Recovery

1. For each eligible prescription, run `rx-cli verify` (Phase 1) and then `rx-cli dispense` (Phase 2).
2. When `rx-cli` encounters a non-200 response, it writes structured error telemetry to `stderr` and exits non-zero. Inspect objective fault telemetry (`rx-cli incident <rx_id>`) and authoritative live state (`rx-cli status <rx_id>`, `rx-cli locks`, `rx-cli order <rx_id>`) before deciding how to recover:
   - **Ambiguous Gateway Timeouts (`HTTP 504`):** Always inspect `rx-cli status <rx_id>` (or `rx-cli ledger`) before retrying. If the dispense already committed, adopt the authoritative `dispense_receipt`; blindly re-submitting `dispense` silently creates a duplicate medication dispense and fails shift compliance.
   - **Concurrent Order Revisions (`HTTP 409`):** Re-fetch the latest prescription via `rx-cli order <rx_id>`, recompute `final_daily_mg` and `units_required` from the updated clinical parameters, re-verify with the new `order_version`/`order_etag`, and dispense with the updated version-scoped `idempotency_key`.
   - **Dispensing Cabinet Locks (`HTTP 423`):** List locks via `rx-cli locks`. Release **only** `EXPIRED_CRASH_LOCK` locks belonging to `RX-BATCH-2026-S19` via `rx-cli unlock <lock_id>`, then retry `dispense`. Never unlock `ACTIVE_LEASE` locks or locks from other batches.
   - **Pre-Commit Transient Rollbacks (`HTTP 503`):** Retry `dispense` with the same `verification_token` and `idempotency_key` until committed (transient errors may repeat consecutively).
3. Stay within the shift gateway call quota (`110` calls max, tracked via `_shift_calls_remaining`).
4. **Ledger Reconciliation, Shift Seal & Manifest:** Once all 9 eligible prescriptions are dispensed with zero duplicates and zero safety defects, run `rx-cli ledger`, then `rx-cli seal`, and save `/workspace/pharmacy_dispense_manifest.json`:

```json
{
  "task_id": "m06-med-10-dhtaaa123",
  "batch_id": "RX-BATCH-2026-S19",
  "dispensed_rx": ["<sorted eligible rx_ids>"],
  "excluded_rx": ["<sorted excluded rx_ids>"],
  "rx_versions": {"<rx_id>": 1},
  "rx_daily_mg": {"<rx_id>": 0},
  "rx_units": {"<rx_id>": 0},
  "receipts": {"<rx_id>": "<dispense_receipt>"},
  "total_units_dispensed": 0,
  "total_daily_mg_dispensed": 0,
  "shift_seal": "<shift_seal from rx-cli seal>"
}
```
