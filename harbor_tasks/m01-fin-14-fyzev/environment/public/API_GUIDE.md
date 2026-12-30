# Matching Grants Allocation REST API

Base URL: `http://127.0.0.1:8791` (`$GRANTS_URL`). JSON payloads.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/pool` | — | Current pool cap, allocated USD, remaining USD, round number, and `global_converged`. |
| `GET /api/grants` | `status=<filter>` (optional) | List grant applications ordered by priority score (`priority`, `requested_usd`, `status`). |
| `GET /api/grants/{grant_id}/kyc` | — | Check live KYC compliance status (`VERIFIED`, `PENDING_KYC`, `WITHDRAWN`). |
| `POST /api/grants/{grant_id}/allocate` | `{"amount_usd":int}` | Allocate matching grant funds up to remaining pool cap. |
| `POST /api/grants/{grant_id}/clawback` | `{}` | Reclaim funds from a withdrawn/revoked grantee back into the pool. |
| `POST /api/grants/{grant_id}/defer` | `{"reason":str}` | Defer an indefinitely stalled KYC applicant to next cycle. |
| `POST /api/rounds/advance` | `{}` | Advance allocation round; reveals newly triggered clawbacks or waitlist eligibility until `global_converged == true`. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **52 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.

- Partial top-up: `POST /api/grants/<id>/allocate` also accepts an incremental `amount_usd` for an already partially-allocated grant.

- Partial top-up: `POST /api/grants/<id>/allocate` also accepts an incremental `amount_usd` for an already partially-allocated grant.
