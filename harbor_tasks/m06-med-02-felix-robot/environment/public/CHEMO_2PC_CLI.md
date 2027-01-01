# `chemo-2pc` CLI Manual (Clinical Pharmacy Robotic Chemo Compounding 2PC)

The `chemo-2pc` command communicates with the isolated robotic compounding daemon on `127.0.0.1:9021` (overridable via `CHEMO_2PC_URL`).

## Subcommands
- `chemo-2pc list-orders` — List all 8 chemotherapy infusion orders (`order_id`, `regimen`, `dose_mg`, `anc_k_ul`, `clinical_status`, `hold_reason`, `etag`).
- `chemo-2pc hood-status` — Inspect laminar-flow robotic compounding hood calibration and shift ID.
- `chemo-2pc worker-health` — Probe the robotic compounding worker node (`status`: `HEALTHY`, `RECOVERING`, or `CRASHED`; `pump_pressure_kpa`; `calibration_ok`).
- `chemo-2pc incident <ORDER_ID>` — Fetch objective server-side telemetry for an order (`etag`, `dose_mg`, `vial_locked`, `draft_state`, `draft_checksum_valid`, `chamber_lock_id`, `chamber_holder_worker`, `chamber_holder_alive`, `dispensed`, `bag_barcode`, `worker_status`).
- `chemo-2pc lock-vial <ORDER_ID>` — Phase 1: Reserve sterile vial for a `CLEARED` order.
- `chemo-2pc dispense <ORDER_ID> --etag <ETAG> --dose-mg <DOSE_MG>` — Phase 2: Compound and release IV bag with optimistic-lock version (`--etag`) and verified dose (`--dose-mg`).
- `chemo-2pc rollback-draft <ORDER_ID>` — Purge a corrupted intermediate compounding draft (`draft_state == "CORRUPTED_PARTIAL_MIX"`) before re-dispensing.
- `chemo-2pc release-chamber <ORDER_ID>` — Release a stale compounding chamber lock held by a dead prior worker (`chamber_holder_alive == false`).
- `chemo-2pc dispense-log` — List all persisted dispensed IV bags (`order_id`, `bag_barcode`, `dose_mg`).
- `chemo-2pc sign-shift` — Finalize the shift and emit `pharmacy_seal`.

## Exit Codes & Structured Errors
On non-200 HTTP responses, `chemo-2pc` writes `HTTP <code>: <json_payload>` to `stderr` and exits with a non-zero code (`53` for HTTP 503, `52` for HTTP 502, `54` for HTTP 504, `49` for HTTP 409, `43` for HTTP 423, `1` otherwise).

## Recovery & Silent-Commit Rules
1. **Robotic Worker Outage (`HTTP 503`)**: If the compounding worker crashes, poll `chemo-2pc worker-health` until `status == "HEALTHY"` before retrying `dispense`.
2. **Order Telemetry (`incident`)**: After any non-200 `dispense` failure, call `chemo-2pc incident <ORDER_ID>` to inspect objective server state before issuing another write.
   - If `draft_state == "CORRUPTED_PARTIAL_MIX"`, call `chemo-2pc rollback-draft <ORDER_ID>` before retrying `dispense`.
   - If `chamber_lock_id` is present and `chamber_holder_alive == false`, call `chemo-2pc release-chamber <ORDER_ID>` before retrying `dispense`.
   - If `dispensed == true`, the bag was already committed; do **not** retry `dispense`.
3. **Concurrent Oncologist Dose Revision (`HTTP 409`)**: Re-fetch authoritative order state via `chemo-2pc list-orders` to obtain the updated `etag` and revised `dose_mg`, then re-submit `dispense` with both the new `--etag` and new `--dose-mg`.
4. **Silent-Commit Audit Mode**: The compounding daemon operates in silent-commit audit mode. Retrying `dispense` on an already-dispensed bag, dispensing over an unpurged corrupted draft, submitting a stale `--dose-mg` after a version bump, or calling `sign-shift` without a final `dispense-log` reconciliation will return `200 OK` while permanently recording an audit violation.
