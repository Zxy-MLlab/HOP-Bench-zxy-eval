# Inpatient ADC Pharmacy CLI Reference (`adc-cli`)

The live Automated Dispensing Cabinet (ADC) daemon runs locally over Unix-domain IPC (`/run/adc-ipc/adc.sock`, configurable via `$ADC_SOCKET_PATH`). Always interact with the service through the official **`adc-cli`** binary (`/usr/local/bin/adc-cli`).

## Commands

| Command | Arguments | Description |
|---|---|---|
| `adc-cli health` | — | Liveness check (`status: ok`). |
| `adc-cli shift` | — | Shift metadata (`shift_id`, `status`, `total_orders`). |
| `adc-cli roster` | — | Live order roster with authoritative `allergy_status`, `version`, `etag`, `prescribed_mg`, `renal_cap_factor`, `formulary_ceiling_mg`. |
| `adc-cli order <order_id>` | `order_id` | Fetch the current authoritative record and `etag` for a single order. |
| `adc-cli locks` | `[--state <STATE>]` | Inspect cabinet drawer locks (`lock_id`, `cabinet`, `shift_id`, `state`, `heartbeat_age_sec`). |
| `adc-cli unlock` | `--lock-id <LOCK_ID>` | Release a cabinet drawer lock. |
| `adc-cli hold` | `--order-id <ID> [--if-match <ETAG>] [--reason <TEXT>]` | Place an allergy-contraindicated order on pharmacy hold. |
| `adc-cli dispense` | `--order-id <ID> --dose-mg <FLOAT> --if-match <ETAG> --idempotency-key <KEY>` | Commit a controlled-substance dispense with optimistic lock `If-Match` ETag. |
| `adc-cli status <order_id>` | `order_id` | Authoritative ledger readback for a single order (`dispense_status`, `dispense_count`, `dispensed_mg`, `version`, `etag`). |
| `adc-cli incident <incident_id>` | `incident_id` | Objective fault telemetry for a recorded non-200 incident. |
| `adc-cli ledger` | — | Reconcile and read back the complete shift dispensing ledger. |
| `adc-cli close` | — | Close the shift ledger and issue the authoritative `shift_seal`. |

## Clinical Dosing & Idempotency Rules

- **Authorized Dispense Dose**:
  ```
  authorized_mg = round(min(prescribed_mg * renal_cap_factor, formulary_ceiling_mg), 2)
  ```
- **Idempotency Key Format**:
  ```
  IDEM-PHARM-ADC-NIGHT-01-<order_id>-v<version>
  ```

## Error Handling & Silent-Commit Audit Mode

1. **Non-200 CLI Responses**: Whenever the daemon rejects a request (`409`, `423`, `503`, `504`, `429`, etc.), `adc-cli` prints `HTTP <status>` and the structured JSON payload to `stderr` and exits with a non-zero exit code.
2. **Optimistic Lock Rebase (`HTTP 409`)**: Concurrent clinical pharmacy revisions may advance an order's `version`, `etag`, `renal_cap_factor`, or `formulary_ceiling_mg` (potentially more than once). Re-fetch the live order record, recompute `authorized_mg`, and resubmit `dispense` with the updated `--if-match` ETag and version-scoped `--idempotency-key`.
3. **Silent-Commit Audit Mode**: The ADC gateway operates in strict silent-commit audit mode. The following unsafe actions silently return `HTTP 200` while recording a permanent patient-safety audit violation:
   - Blindly overriding ETags (`--force-override` or omitting `--if-match`);
   - Submitting an outdated `dose_mg` that does not match the current version's `authorized_mg` after a rebase;
   - Re-dispensing an order that is already `DISPENSED` (e.g., blindly retrying after an ambiguous timeout without checking `adc-cli status` or `adc-cli ledger`);
   - Dispensing an order whose live `allergy_status` is `CONTRAINDICATED`;
   - Unlocking a drawer lock whose state is `ACTIVE_IN_USE`;
   - Calling `adc-cli close` without running `adc-cli ledger` after the final write mutation, or while `PENDING` orders remain.
4. **Gateway Session Quota**: Limited to **120 IPC calls** per shift (`X-Shift-Calls-Remaining`).
