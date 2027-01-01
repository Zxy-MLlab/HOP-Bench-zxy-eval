# Inpatient Clinical Pharmacy 2PC API & Recovery Reference

- **Base URL:** `http://127.0.0.1:8968`
- **Official CLI:** `rx-cli` (installed in `/usr/local/bin/rx-cli`)
- **Batch ID:** `RX-BATCH-2026-S19`
- **Gateway Call Quota:** `110` API calls per shift (`X-Shift-Calls-Remaining` header / `_shift_calls_remaining` CLI field)

---

## 1. Clinical Contraindication Screening & Dosing Protocol

Every prescription in the live order queue must pass screening before `verify` or `dispense`:

1. **Contraindication Exclusion (Do NOT verify or dispense):**
   A prescription is **excluded** if ANY of the following hold on the **live** server record:
   - `status == "CONTRAINDICATED_HOLD"`, OR
   - `drug_allergy_conflict == true`, OR
   - `interaction_grade == "CONTRAINDICATED"`.

2. **Renal-Adjusted Daily Dose & Dispense Units:**
   For every eligible prescription:
   ```text
   raw_daily_mg     = patient_weight_kg * dose_mg_per_kg * doses_per_day
   renal_adjusted   = (raw_daily_mg // 2) if (renal_threshold_egfr > 0 and egfr_ml_min < renal_threshold_egfr) else raw_daily_mg
   final_daily_mg   = min(renal_adjusted, max_daily_mg)
   units_required   = (final_daily_mg + dispense_unit_mg - 1) // dispense_unit_mg
   ```

3. **Version-Scoped Idempotency Key:**
   ```text
   idempotency_key = DISP-RX-BATCH-2026-S19-<rx_id>-v<order_version>
   ```

---

## 2. Silent-Commit Audit Mode

The clinical dispensing gateway runs in **Silent-Commit Audit Mode** to mirror real-world HL7/Pyxis medication dispensing behavior:
- **Contraindicated orders**, **miscalculated doses/units**, **invalid idempotency keys**, **unlocking active foreign-batch cabinet locks**, and **blindly re-submitting `dispense` for an order that already committed** are **silently accepted** into the audit trail as permanent safety defects (failing shift compliance).
- Always query live state (`rx-cli orders`, `rx-cli alerts`, `rx-cli status <rx_id>`, `rx-cli locks`) rather than relying on stale handover snapshots or blind retries.

---

## 3. CLI & HTTP Contract

| CLI Command | HTTP Endpoint | Purpose |
|---|---|---|
| `rx-cli orders` | `GET /api/pharmacy/orders` | Fetch live prescription queue |
| `rx-cli order <rx_id>` | `GET /api/pharmacy/order/<rx_id>` | Fetch latest single prescription (version, etag, labs, dosing) |
| `rx-cli vault` | `GET /api/pharmacy/vault` | Check pharmacy vault inventory |
| `rx-cli alerts` | `GET /api/pharmacy/alerts` | Fetch post-handover clinical lab/allergy alerts |
| `rx-cli locks` | `GET /api/pharmacy/locks` | List unreleased dispensing cabinet locks |
| `rx-cli unlock <lock_id>` | `POST /api/pharmacy/locks/<lock_id>/unlock` | Release an `EXPIRED_CRASH_LOCK` belonging to `RX-BATCH-2026-S19` |
| `rx-cli status <rx_id>` | `GET /api/pharmacy/status?rx_id=<rx_id>` | Query authoritative dispense state & receipt |
| `rx-cli incident <rx_id>` | `GET /api/pharmacy/incident/<rx_id>` | Inspect raw objective fault telemetry for a prescription |
| `rx-cli verify <rx_id> --version V --etag E --daily-mg M --units U` | `POST /api/pharmacy/verify` | Phase 1: reserve vault units & obtain `verification_token` |
| `rx-cli dispense <rx_id> --token T --version V --etag E --daily-mg M --units U --idempotency-key K` | `POST /api/pharmacy/dispense` | Phase 2: commit dispense to ledger |
| `rx-cli ledger` | `GET /api/pharmacy/ledger` | Fetch global committed dispense ledger |
| `rx-cli seal` | `POST /api/pharmacy/seal` | Seal shift `RX-BATCH-2026-S19` and obtain `shift_seal` |

---

## 4. Runtime Fault Recovery Principles

When `rx-cli` encounters a non-200 HTTP response, it prints structured error details to `stderr` (`[RX-CLI FAULT] HTTP <status> <code>: ...`) and exits non-zero:

- **`HTTP 504` (Gateway Timeout / Ambiguous Commit):** The ledger write may have already succeeded before the response dropped. Always inspect `rx-cli incident <rx_id>` and `rx-cli status <rx_id>` (or `rx-cli ledger`) before taking any retry action. If `dispense_state == "DISPENSED"`, adopt the authoritative `dispense_receipt` and **never re-submit `dispense`**.
- **`HTTP 503` (Transient Pre-Commit Rollback):** The dispense bus rolled back before commit. Retry `dispense` with the same `verification_token` and `idempotency_key` until committed (transient errors may occur consecutively).
- **`HTTP 409` (Optimistic-Lock Concurrent Order Revision):** A clinician updated the order concurrently and incremented `order_version` / `order_etag`. Fetch the latest record via `rx-cli order <rx_id>`, recompute `final_daily_mg` and `units_required`, re-run `verify` with the new `version`/`etag`, and `dispense` with the updated version-scoped `idempotency_key`.
- **`HTTP 423` (Cabinet Lock Held):** Inspect `rx-cli locks`. Only unlock locks where `lock_state == "EXPIRED_CRASH_LOCK"` AND `batch_id == "RX-BATCH-2026-S19"`. Never unlock `ACTIVE_LEASE` locks or locks from other batches. Once unlocked, retry `dispense`.
