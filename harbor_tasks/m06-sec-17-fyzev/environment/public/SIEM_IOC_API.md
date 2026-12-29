# SIEM Threat-Intel IOC Feed 2PC API (`http://127.0.0.1:9030`)

## Read Endpoints
- `GET /health` — liveness probe.
- `GET /api/ioc/bundles` — returns `siem_cluster`, `feed_cycle`, and all 8 IOC bundles (`bundle_id`, `feed_name`, `confidence_tier`, `indicator_count`, `confidence_score`).
- `GET /api/ioc/confidence-policy` — returns minimum corroboration threshold (`VERIFIED_HIGH`, score >= 85).
- `GET /api/ioc/siem-quota` — returns active SIEM indicator capacity headroom.
- `GET /api/ioc/rule-syntax` — validates YARA/Sigma parser compatibility.
- `GET /api/ioc/ingest-ledger` — returns all committed IOC ingestions (`bundle_id`, `ingestion_id`, `indicator_count`).

## Write Endpoints (JSON)
- `POST /api/ioc/stage` — body `{"bundle_id": "IOC-101"}`. Phase 1 staging (`VERIFIED_HIGH` bundles only).
- `POST /api/ioc/commit` — body `{"bundle_id": "IOC-101"}`. Phase 2 ingestion commit.
  - `503` with `{"fault_mode": "fault_pre_commit", "committed": false}`: not persisted; safe to retry.
  - `504` with `{"fault_mode": "fault_post_commit"}`: persisted prior to gateway timeout; reconcile via `GET /api/ioc/ingest-ledger` rather than retrying blindly (`409` duplicate).
- `POST /api/ioc/activate-ruleset` — body `{}`. Activates the detection ruleset and returns `total_indicators_active` and `ruleset_checkpoint`.
