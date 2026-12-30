# Branch FX Settlement & Multi-Wave Clearing REST API

Base URL: `http://127.0.0.1:8790` (`$FX_URL`). JSON payloads.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/branches` | — | List active regional branches (`BR-EU`, `BR-APAC`, `BR-NA`). |
| `GET /api/branches/{branch}/feed` | `cursor=0` | Fetch paginated FX ledger items (`items`, `watermark`, `pending`, `desk_closed`, `next_cursor`). |
| `POST /api/branches/{branch}/seal` | `{"boundary_cursor":int,"total_cents":int}` | Seal branch ledger once fully converged (`watermark >= 100` and `pending == 0`). |
| `GET /api/corrections` | — | Fetch central FX rate-correction queue (populated after branch sealing). |
| `POST /api/corrections/{corr_id}/offset` | `{"matched_principal_cents":int}` | Match offsetting principal for zero-net opposite-leg corrections. |
| `POST /api/corrections/{corr_id}/present` | `{"net_delta_cents":int}` | Present a correction for central clearing; returns `ticket_id`. |
| `POST /api/corrections/{corr_id}/quarantine` | `{"reason":str}` | Dead-letter a permanently failing correction after repeated transient failures. |
| `GET /api/tickets/{ticket_id}/events` | `cursor=0` | Drain asynchronous settlement events (`events`, `local_cutoff`, `final`, `next_cursor`). |
| `POST /api/clearing/close` | `{}` | Close global FX clearing cycle. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **65 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
