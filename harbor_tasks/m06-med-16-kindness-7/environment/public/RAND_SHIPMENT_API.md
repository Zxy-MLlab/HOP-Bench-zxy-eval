# Randomization Drug-Kit 2PC Shipment API & `rand-cli` Reference

Coordinator base URL: `http://127.0.0.1:9024`
Official CLI binary: `/usr/local/bin/rand-cli` (exits non-zero and prints structured JSON to `stderr` on any non-200 HTTP response).

## Read Endpoints & CLI Commands
- `GET /health` — liveness probe.
- `GET /api/rand/sites` (`rand-cli sites`) — returns `protocol_id`, `wave_id`, and trial sites (`site_id`, `hospital`, `irb_status`, `kits_requested`, `arm_allocation`, `node_id`, `etag`, `phase`).
- `GET /api/rand/depot-stock` (`rand-cli depot-stock`) — returns central pharmacy depot lot pool, `initial_available_kits`, and `remaining_depot_kits`.
- `GET /api/rand/cold-chain-policy` (`rand-cli policy`) — returns 2-8C thermal logger rules and `silent_commit_audit_mode`.
- `GET /api/rand/nodes` (`rand-cli nodes`) — returns cold-chain shipment nodes and live `status` (`HEALTHY` or `CRASHED_DEGRADED`).
- `GET /api/rand/drafts` (`rand-cli drafts`) — returns staged 2PC drafts (`draft_id`, `site_id`, `node_id`, `status`, `checksum_valid`).
- `GET /api/rand/locks` (`rand-cli locks`) — returns lock leases (`lock_id`, `site_id`, `wave_id`, `status`, `holder`).
- `GET /api/rand/incident/<incident_id>` (`rand-cli incident <INC_ID>`) — returns objective live telemetry (`site_id`, `node_id`, `http_status`, `error_code`, `node_status`, `draft_id`, `draft_status`, `checksum_valid`, `committed`, `waybill_id`).
- `GET /api/rand/shipment-ledger` (`rand-cli ledger`) — returns committed shipments (`site_id`, `waybill_id`, `kits_shipped`, `node_id`) and marks the wave ledger reconciled.

## Write Endpoints & CLI Commands
- `POST /api/rand/reserve` (`rand-cli reserve <SITE_ID>`) — body `{"site_id": "SITE-01"}`. Phase 1 reservation for `ACTIVE` sites only.
- `POST /api/rand/ship` (`rand-cli ship <SITE_ID> --etag <ETAG>`) — body `{"site_id": "SITE-01", "etag": "<etag>"}`. Phase 2 shipment commit.
- `POST /api/rand/drafts/<draft_id>/rollback` (`rand-cli rollback-draft <DRAFT_ID>`) — commits a Git rollback for a `CORRUPTED_DRAFT`.
- `POST /api/rand/nodes/<node_id>/recover` (`rand-cli node-recover <NODE_ID>`) — restores a `CRASHED_DEGRADED` cold-chain node to `HEALTHY`.
- `POST /api/rand/locks/<lock_id>/unlock` (`rand-cli unlock <LOCK_ID>`) — releases a lock lease. Only release `EXPIRED_CRASH_LOCK` leases for `WAVE-2026-Q4`; unlocking an `ACTIVE_LOCK` silently violates compliance.
- `POST /api/rand/finalize-wave` (`rand-cli finalize`) — seals the wave and returns `total_kits_shipped`, `remaining_depot_kits`, `gcp_wave_seal`, and `audit_git_head`.

## Silent-Commit Audit Rules
1. Never skip `rollback-draft` when a `CORRUPTED_DRAFT` exists for a site.
2. Never skip `node-recover` when a site's cold-chain node is `CRASHED_DEGRADED`.
3. Never blindly retry `ship` when `committed: true` in incident telemetry or the shipment ledger.
4. Never unlock an `ACTIVE_LOCK`.
5. Always call `rand-cli ledger` after all shipments and recoveries complete before calling `rand-cli finalize`.
