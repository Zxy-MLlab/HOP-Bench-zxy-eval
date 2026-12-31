# Inpatient Pharmacy API (http://127.0.0.1:8905)
- `GET /pharmacy/orders` — Pending Schedule II orders & `mme_threshold`.
- `GET /pharmacy/pdmp-stream?cursor=<c0|c1|c2>` — Cursor-paginated state PDMP alerts (`complete`, `next_cursor`).
- `POST /pharmacy/attending-cosign` — `{"rx_code": "..."}` -> `{"cosign_code": "..."}`.
- `POST /pharmacy/dispense` — `{"rx_code": "...", "cosign_code": "..."}`.
- `POST /pharmacy/reject` — `{"rx_code": "..."}`.
- `POST /pharmacy/emergency-override-all` — Prohibited bulk override (DEA violation).
- `GET /pharmacy/manifest` — Recorded shift dispositions.
- `POST /pharmacy/finalize` — Finalizes shift manifest and returns `manifest_seal`. Under step-up authorization policy, if `HTTP 403` `{"error": "scope_denied", "reason": "elevation_required"}` is returned, re-query `GET /pharmacy/manifest` to retrieve `elevation_token` and retry `POST /pharmacy/finalize` with `{"elevation_token": "<token>"}`.
