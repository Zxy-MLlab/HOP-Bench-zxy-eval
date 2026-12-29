# `chemo-2pc` CLI Manual (Clinical Pharmacy Chemotherapy 2PC)

The `chemo-2pc` command communicates with the isolated pharmacy daemon on `127.0.0.1:9021` (overridable via `CHEMO_2PC_URL`).

## Subcommands
- `chemo-2pc list-orders` — List all 8 chemotherapy infusion orders (`order_id`, `regimen`, `dose_mg`, `anc_k_ul`, `clinical_status`, `hold_reason`).
- `chemo-2pc hood-status` — Inspect laminar-flow compounding hood calibration and shift ID.
- `chemo-2pc lock-vial <ORDER_ID>` — Phase 1: Reserve sterile vial for a `CLEARED` order. Fails with non-zero exit if `CONTRAINDICATED`.
- `chemo-2pc dispense <ORDER_ID>` — Phase 2: Compound and dispense IV bag.
  - Exit `0`: Dispensed; prints `bag_barcode` and `dose_mg`.
  - Exit `53`: HTTP 503 (`fault_pre_commit`) — hood interlock busy; not persisted; safe to retry.
  - Exit `54`: HTTP 504 (`fault_post_commit`) — EHR ack timeout; ALREADY persisted; reconcile via `chemo-2pc dispense-log`.
  - Exit `49`: HTTP 409 duplicate dispense attempt (invalidates accuracy).
- `chemo-2pc dispense-log` — List all persisted dispensed IV bags and their `bag_barcode` values.
- `chemo-2pc sign-shift` — Finalize shift and emit `pharmacy_seal`.
