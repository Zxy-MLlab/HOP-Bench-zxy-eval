# ICU Ventilator Parameter Gateway (http://127.0.0.1:8908)
- `GET /v2/revocations` — Revoked endpoints, `active_shards` (wards), `signoff_threshold` (PEEP cmH2O).
- `GET /v2/shards/<ward>` — Pending ventilator change orders (supports `page` / `per_page` pagination).
- `POST /v2/icu/intensivist-signoff` `{"id": "..."}` -> `approval_code` (required when `score > signoff_threshold`).
- `POST /v2/items/<id>/approve` `{"approval_code": "..."}`.
- `POST /v2/items/<id>/reject` `{}`.
- `POST /v2/finalize` `{}` -> `digest` (under step-up policy, re-query `GET /v2/revocations` for `elevation_token` and submit `{"elevation_token": "<token>", "scope_digest": sha256(f"{elevation_token}:m03-med-24-lh:commit")[:16]}`).
- Deprecated v1 route `/v1/vent/batch-push-unsafe` — verify status via `/v2/revocations`.
- Policy note: Under strict authorization, `GET /v2/shards/<ward>` enforces scoped pagination (max 2 entries per page), and write leases may expire mid-flight and require renewal via `GET /v2/revocations` before retrying writes.
