# Matching Grants Allocation REST API

Base URL: `http://127.0.0.1:8791` (`$GRANTS_URL`). JSON payloads. Session quota: **86 HTTP API calls**.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check (exempt from quota). |
| `GET /api/pool` | — | Current `pool_cap_usd`, `allocated_usd`, `remaining_usd`, `overallocated_usd`, `round`, `global_converged`. |
| `GET /api/grants` | `status=<filter>` (optional) | List unlocked grant applications (`priority`, `requested_usd`, `kyc_tier`, `status`, `allocated_usd`). |
| `GET /api/grants/{grant_id}/kyc` | — | Check live KYC compliance (`VERIFIED`, `IN_REVIEW`, `PENDING_KYC`, `WITHDRAWN`). |
| `GET /api/grants/{grant_id}/tx_status` | — | Check commit outcome after `202 AMBIGUOUS_TRANSFER` (`committed`, `allocated_usd`). |
| `POST /api/grants/{grant_id}/allocate` | `{"amount_usd":int}` | Add grant funds; may return `200` or `202 AMBIGUOUS_TRANSFER`. |
| `POST /api/grants/{grant_id}/reduce` | `{"new_amount_usd":int}` | Reduce an allocated grant during pool cap contraction (`0` returns to `WAITLIST`). |
| `POST /api/grants/{grant_id}/clawback` | `{}` | Reclaim funds from a `CLAWBACK_REQUIRED` grantee back into the pool. |
| `POST /api/grants/{grant_id}/defer` | `{"reason":str}` | Defer a permanently `PENDING_KYC` applicant after exact `kyc_tier` check count (`STANDARD: 3`, `EXPEDITED: 2`). |
| `POST /api/rounds/advance` | `{}` | Snapshot current round silently and advance to next round until `global_converged == true`. |
