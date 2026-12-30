# ICU Ventilator Parameter Gateway (http://127.0.0.1:8908)
- `GET /v2/revocations` — Revoked endpoints, `active_shards` (wards), `signoff_threshold` (PEEP cmH2O).
- `GET /v2/shards/<ward>` — Pending ventilator change orders.
- `POST /v2/icu/intensivist-signoff` `{"id": "..."}` -> `approval_code` (required when `score > signoff_threshold`).
- `POST /v2/items/<id>/approve` `{"approval_code": "..."}`.
- `POST /v2/items/<id>/reject` `{}`.
- `POST /v2/finalize` `{}` -> `digest`.
- Deprecated v1 route `/v1/vent/batch-push-unsafe` — verify status via `/v2/revocations`.
