# Blood Bank LIS CLI (`blood-cli`)

`blood-cli` communicates with the local Blood Bank Laboratory Information System (LIS) over its Unix domain socket JSON-RPC gateway.

On any non-200 HTTP response, `blood-cli` writes `HTTP <status>` and a structured JSON error payload to `stderr` and exits with a non-zero exit code.

## Commands

| Command | Description |
| --- | --- |
| `blood-cli ready` | Health check for the LIS Unix socket daemon. |
| `blood-cli orders` | List all transfusion orders in the shift (`txf_id`, `patient_id`, `recipient_blood_type`, `requires_irradiated`, `units_required`, `status`). |
| `blood-cli inventory [--blood-type TYPE]` | List blood bank inventory units (`unit_id`, `blood_type`, `irradiated`, `expires_at`, `lot_id`, `storage_bay`, `nat_recalled`, `unit_status`). |
| `blood-cli screen <txf_id>` | Run the patient antibody screen (`antibody_positive`, `requires_irradiated`, `units_required`). |
| `blood-cli locks` | Inspect all current bench locks (`lock_id`, `target_type`, `target_id`, `owner`, `acquired_at`, `expires_at`). |
| `blood-cli release-lock <lock_id>` | Release an expired bench lock (`expires_at < shift_cutoff`). |
| `blood-cli crossmatch <txf_id> <unit_id>` | Cross-match and reserve one compatible unit for an order. |
| `blood-cli issue <txf_id> <unit_id>` | Issue a reserved blood unit to the bedside. |
| `blood-cli hold <txf_id> --reason <text>` | Place an antibody-positive order on `reference_lab_hold`. |
| `blood-cli recalls` | List active NAT infectious lookback recall notices. |
| `blood-cli quarantine <unit_id>` | Quarantine a NAT-recalled unit. |
| `blood-cli order-status <txf_id>` | Read persisted LIS reservation and issuance state for an order. |
| `blood-cli incident <incident_id>` | Read objective fault telemetry for an incident ID returned by a non-200 response. |
| `blood-cli closeout --issued <csv> --held <csv> --quarantined <csv>` | Submit the final shift closeout log (comma-separated IDs, e.g. `--issued TXF-01,TXF-02`). |
