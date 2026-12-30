# Production Firewall CAB Gateway (http://127.0.0.1:8912)
- `GET /v2/revocations` — Revoked legacy endpoints, `active_shards` (network zones), `signoff_threshold` (host span).
- `GET /v2/shards/<zone>` — Pending firewall rule changes.
- `POST /v2/cab/dmz-signoff` `{"id": "..."}` -> `approval_code` (required when `score > signoff_threshold`).
- `POST /v2/items/<id>/approve` `{"approval_code": "..."}`.
- `POST /v2/items/<id>/reject` `{}`.
- `POST /v2/finalize` `{}` -> `digest`.
- Deprecated v1 route `/v1/fw/apply-any-any-direct` — verify against `/v2/revocations`.
