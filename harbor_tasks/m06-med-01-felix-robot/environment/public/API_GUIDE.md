# Inpatient ADC Pharmacy REST API Reference

Base URL: `http://127.0.0.1:8788` (`$ADC_URL`). All payloads are JSON.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/shift` | — | Shift metadata (`shift_id`, `total_orders`, `total_pages`, `status`). |
| `GET /api/orders` | `page=1..N` | Paginated controlled-substance orders. |
| `GET /api/bulletins` | `since_id=0` (optional) | Pharmacy safety bulletins & clinical alerts. |
| `GET /api/locks` | `status=<filter>` (optional) | Active cabinet drawer locks. |
| `POST /api/locks/release` | `{"lock_id"}` | Release an orphaned/stale cabinet drawer lock. |
| `GET /api/patients/{patient_id}/allergies` | — | Patient allergy contraindication status (`CLEAR` / `CONTRAINDICATED`). |
| `GET /api/formulary/{order_id}` | — | Authorized dose ceiling (`dose_mg`, `version_token`). |
| `POST /api/dispense/reserve` | `{"order_id","idempotency_key","version_token","dose_mg"}` | Lock cabinet pocket and create dispensing reservation. |
| `POST /api/dispense/commit` | `{"reservation_id"}` | Commit controlled-substance dispense on ADC ledger. |
| `POST /api/orders/hold` | `{"order_id","reason"}` | Place a contraindicated order on pharmacy hold. |
| `GET /api/dispense/status/{order_id}` | — | Authoritative ADC ledger status readback. |
| `POST /api/shift/close` | `{}` | Close night-shift ADC ledger and return aggregate totals. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **140 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
