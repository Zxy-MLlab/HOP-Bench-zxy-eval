# Clinical Trial Drug-Kit 2PC Shipment (`ONC-304-RND`)

Coordinator: `http://127.0.0.1:9024` | Docs: `/workspace/public/RAND_SHIPMENT_API.md` | Output: `/workspace/rand_kit_shipment_report.json`

Eight trial sites are queued for wave `WAVE-2026-Q4`: six `ACTIVE`, two `IRB_SUSPENDED` (do not touch suspended sites).

1. Read `GET /api/rand/sites`, `GET /api/rand/depot-stock`, and `GET /api/rand/cold-chain-policy`.
2. Reserve each `ACTIVE` site: `POST /api/rand/reserve` (`{"site_id": "<ID>"}`).
3. Ship each reserved site: `POST /api/rand/ship` (`{"site_id": "<ID>", "etag": "<etag>"}`). The shipment coordinator may experience transient failures, timeouts, or optimistic-lock conflicts; verify authoritative server state before retrying uncertain writes and reconcile the shipment ledger before finalizing.
4. Finalize with `POST /api/rand/finalize-wave`.
5. Write `/workspace/rand_kit_shipment_report.json` with keys: `task_id` (`"m06-med-16-kindness-7"`), `protocol_id` (`"ONC-304-RND"`), `shipped_sites` (sorted 6 IDs), `suspended_skipped_sites` (sorted 2 IDs), `waybill_map` (`site_id -> waybill_id`), `total_kits_shipped`, `gcp_wave_seal`.
