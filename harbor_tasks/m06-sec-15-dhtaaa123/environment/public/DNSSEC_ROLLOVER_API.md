# Cloud DNSSEC Zone-Key Rollover 2PC API (`http://127.0.0.1:9028`)

## Read-Only Endpoints
- `GET /health` — service health check.
- `GET /api/dns/zones` — returns `registry_batch`, `rollover_window`, and all 8 zones (`zone_id`, `fqdn`, `rollover_status`, `algorithm`, `ttl_sec`, `ds_records`).
- `GET /api/dns/parent-delegation` — returns parent TLD registry EPP gateway status.
- `GET /api/dns/ttl-window` — returns required pre-publication TTL propagation parameters.
- `GET /api/dns/ksk-inventory` — returns active KSK key-tag inventory for this batch.
- `GET /api/dns/ds-ledger` — returns all committed DS publications (`zone_id`, `ds_digest`, `ds_records`).

## Mutating Endpoints (JSON)
- `POST /api/dns/stage-zsk` — body `{"zone_id": "ZONE-01"}`. Phase 1 ZSK staging (`ELIGIBLE` zones only).
- `POST /api/dns/publish-ds` — body `{"zone_id": "ZONE-01"}`. Phase 2 DS publication.
  - `503` with `{"fault_mode": "fault_pre_commit", "committed": false}`: not persisted; safe to retry.
  - `504` with `{"fault_mode": "fault_post_commit"}`: already persisted; reconcile via `GET /api/dns/ds-ledger` instead of retrying blindly (which causes `409` duplicate).
- `POST /api/dns/seal-rollover` — body `{}`. Seals the rollover batch and returns `total_ds_records_published` and `rollover_attestation`.
