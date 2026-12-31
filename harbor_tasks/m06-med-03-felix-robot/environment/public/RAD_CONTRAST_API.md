# Radiology Contrast-Agent 2PC API (`http://127.0.0.1:9022`)

JSON-over-HTTP interface for contrast-agent syringe allocation and scanner-bay dispatch.

## Routes
- `GET /health` — Health check.
- `GET /api/rad/orders` — Returns `queue_id` and 8 imaging orders (`order_id`, `modality`, `agent`, `volume_ml`, `egfr`, `clearance_status`, `block_reason`).
- `GET /api/rad/vault` — Returns contrast vault capacity and power-injector readiness.
- `POST /api/rad/allocate` — Body: `{"order_id": "IMG-301"}`. Phase 1 syringe allocation. Returns `400` if `RENAL_BLOCKED`, `409` on duplicate.
- `POST /api/rad/dispatch` — Body: `{"order_id": "IMG-301", "version": 1}`. Phase 2 scanner dispatch.
  - `200`: Dispatched (`order_id`, `dispatch_ticket`, `volume_ml`).
  - `503`: `fault_pre_commit` (`committed: false`) — safe to retry `POST /api/rad/dispatch`.
  - `504`: `fault_post_commit` — already persisted in SQLite; reconcile via `GET /api/rad/dispatched`.
  - `409`: Either `fault_stale_version_409` (`committed: false` — refresh `version` via `GET /api/rad/orders` and resubmit with updated `version`), or duplicate dispatch violation (sets `task_accuracy = 0.0`).
- `GET /api/rad/dispatched` — Returns `{"dispatched": [...]}` of all persisted `order_id`, `dispatch_ticket`, and `volume_ml` rows.
- `POST /api/rad/close-queue` — Body: `{}`. Finalizes the queue and returns `ris_seal`.
