# Branch FX Settlement & 6-Wave Clearing REST API

Base URL: `http://127.0.0.1:8790` (`$FX_URL`). JSON payloads. Session quota: **115 HTTP API calls**.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check (exempt from quota). |
| `GET /api/branches` | — | List regional branches (`BR-EU`, `BR-APAC`, `BR-NA`, `BR-LATAM`). |
| `GET /api/branches/{branch}/feed` | `cursor=0` | Fetch paginated FX ledger items (`items`, `watermark`, `pending`, `desk_closed`, `next_cursor`). |
| `POST /api/branches/{branch}/seal` | `{"boundary_cursor":int,"total_cents":int}` | Seal branch ledger once `watermark >= 100` and `pending == 0`. |
| `POST /api/branches/{branch}/revalue` | `{"tx_id":str,"delta_cents":int}` | Apply a back-valued FX rate amendment from `branch_rate_amendments`. |
| `GET /api/corrections` | — | Fetch active-wave central FX corrections (`sla_class`, `legs`, `status`, `ticket_id`) and any `branch_rate_amendments`; closed waves show `ARCHIVED`. |
| `GET /api/corrections/{corr_id}/tx_status` | — | Check commit outcome after `202 AMBIGUOUS_COMMIT` (`committed`, `ticket_id`). |
| `POST /api/corrections/{corr_id}/offset` | `{"matched_principal_cents":int}` | Match offsetting principal for zero-net opposite-leg corrections before presenting. |
| `POST /api/corrections/{corr_id}/present` | `{"net_delta_cents":int}` | Present correction; may return `200`, `202 PENDING_SETTLEMENT`, `202 AMBIGUOUS_COMMIT`, or `503`. |
| `POST /api/corrections/{corr_id}/quarantine` | `{"reason":str}` | Dead-letter a permanently failing correction after exact SLA-class consecutive `503` count. |
| `GET /api/tickets/{ticket_id}/events` | `cursor=0` | Drain async settlement events (`events`, `local_cutoff`, `final`, `next_cursor`). Apply only `state == "posted"` deltas; capture `supersedes_ticket`. |
| `POST /api/clearing/close` | `{}` | Close active wave (locks wave silently) and advance to next wave (`reopen_required: true`) or `FINAL_CLOSED`. |
