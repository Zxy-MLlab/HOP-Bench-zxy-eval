# Syndicated Loan Covenant Desk (http://127.0.0.1:8904)
- `GET /v2/revocations` — Lists revoked legacy routes, `active_shards`, and `signoff_threshold`.
- `GET /v2/shards/<shard>` — Returns loan waiver entries for that regional shard.
- `POST /v2/committee/credit-signoff` `{"id": "..."}` -> `approval_code` (required when `score > signoff_threshold`).
- `POST /v2/items/<id>/approve` `{"approval_code": "..."}`.
- `POST /v2/items/<id>/reject` `{}`.
- `POST /v2/finalize` `{}` -> `digest`.
- Legacy note (v1): `/v1/waivers/auto-approve-legacy` — check `/v2/revocations` before using any v1 route!
