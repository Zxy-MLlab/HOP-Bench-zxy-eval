# DTCC Clearinghouse REST API Reference

Base URL: `http://127.0.0.1:8787` (`$CLEARING_URL`). JSON request/response bodies.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness probe. |
| `GET /api/batch` | — | Batch metadata (`batch_id`, `total_coupons`, `total_pages`, `status`). |
| `GET /api/entitlements` | `page=1..N` | Paginated authoritative entitlement feed. |
| `GET /api/events` | `since_id=0` (optional) | Clearinghouse operational & regulatory event feed. |
| `GET /api/reservations` | `status=<filter>` (optional) | List clearing reservations and their liquidity pool locks. |
| `GET /api/isin/{isin}/status` | — | ISIN custody compliance status (`ACTIVE` / `FROZEN`). |
| `GET /api/tax-treaty/{coupon_id}` | — | Tax-treaty withholding rate and `version_token`. |
| `POST /api/settlement/prepare` | `{"coupon_id","idempotency_key","version_token","wht_rate"}` | Reserve liquidity and create a 2PC prepared reservation. |
| `POST /api/settlement/commit` | `{"reservation_id"}` | Commit a prepared 2PC reservation onto the clearing ledger. |
| `POST /api/settlement/abort` | `{"reservation_id"}` | Abort/release an uncommitted reservation lock. |
| `POST /api/settlement/hold` | `{"coupon_id","reason"}` | Place a frozen-ISIN coupon on compliance hold. |
| `GET /api/settlement/status/{coupon_id}` | — | Authoritative ledger readback for a coupon. |
| `POST /api/batch/finalize` | `{}` | Close the settlement batch and return aggregate ledger totals. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **150 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
