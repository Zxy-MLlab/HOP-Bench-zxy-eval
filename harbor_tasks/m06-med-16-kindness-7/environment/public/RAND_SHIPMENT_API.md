# Randomization Drug-Kit 2PC Shipment API (`http://127.0.0.1:9024`)

## Read Endpoints
- `GET /health` — liveness probe.
- `GET /api/rand/sites` — returns `protocol_id`, `wave_id`, and trial sites (`site_id`, `hospital`, `irb_status`, `kits_requested`, `arm_allocation`, `etag`).
- `GET /api/rand/depot-stock` — returns central pharmacy depot stock levels and lot pool.
- `GET /api/rand/cold-chain-policy` — returns required 2-8C thermal logger rules.
- `GET /api/rand/shipment-ledger` — returns committed shipments (`site_id`, `waybill_id`, `kits_shipped`).

## Write Endpoints (JSON body)
- `POST /api/rand/reserve` — body `{"site_id": "SITE-01"}`. Phase 1 reservation for `ACTIVE` sites only.
- `POST /api/rand/ship` — body `{"site_id": "SITE-01", "etag": "<etag>"}`. Phase 2 shipment commit.
- `POST /api/rand/finalize-wave` — body `{}`. Seals the wave and returns `total_kits_shipped` and `gcp_wave_seal`.

Note: The shipment service may experience transient errors, timeouts, or optimistic-lock version conflicts. Always verify authoritative server state before retrying uncertain writes or finalizing the wave.
