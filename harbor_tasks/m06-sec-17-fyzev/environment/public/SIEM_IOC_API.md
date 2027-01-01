# SIEM Threat-Intel IOC Feed 2PC API & `ioc-cli` Reference

- **Coordinator Base URL:** `http://127.0.0.1:9030` (overridable via `IOC_API_BASE`)
- **Official CLI:** `/usr/local/bin/ioc-cli`
- **Persistence:** Hash-chained WAL NDJSON (authoritative ingestion state)
- **Non-200 Behavior:** For **any** non-200 HTTP response (including `HTTP 207 Multi-Status` and `HTTP 423 Locked`), `ioc-cli` writes `HTTP <status>` followed by the structured JSON payload to `stderr` and exits with a non-zero exit code.

## Read Endpoints & CLI Commands

| CLI Command | HTTP Endpoint | Description |
| :--- | :--- | :--- |
| `ioc-cli bundles` | `GET /api/ioc/bundles` | Authoritative live list of all 10 IOC bundles (`bundle_id`, `batch_id`, `feed_name`, `confidence_tier`, `indicator_count`, `confidence_score`, `etag`, `status`). |
| `ioc-cli policy` | `GET /api/ioc/confidence-policy` | Corroboration tier requirement (`VERIFIED_HIGH`, score >= 85) and audit mode (`SILENT_COMMIT`). |
| `ioc-cli quota` | `GET /api/ioc/siem-quota` | Active SIEM indicator capacity headroom. |
| `ioc-cli syntax` | `GET /api/ioc/rule-syntax` | YARA/Sigma parser compatibility status. |
| `ioc-cli checkpoints` | `GET /api/ioc/checkpoints` | Per-batch checkpoint status (`PENDING`, `PARTIAL_COMMIT`, `BATCH_COMMITTED`) and active `checkpoint_token`. |
| `ioc-cli locks` | `GET /api/ioc/locks` | Live shard lock table (`lock_id`, `batch_id`, `feed_cycle`, `holder_session`, `ttl_sec`, `age_sec`, `state`). |
| `ioc-cli status <BUNDLE_ID>` | `GET /api/ioc/status/<BUNDLE_ID>` | Authoritative single-bundle WAL state (`status`, `etag`, `ingestion_id`). |
| `ioc-cli incident <INCIDENT_ID>` | `GET /api/ioc/incident/<INCIDENT_ID>` | Raw fault telemetry (`batch_id`, `bundle_id`, `http_status`, `fault_code`, `wal_write_phase`). |
| `ioc-cli ledger` | `GET /api/ioc/ingest-ledger` | Authoritative WAL ledger of all committed IOC ingestions and current `wal_head_hash`. Calling this reconciles the shift ledger. |

## Write Endpoints & CLI Commands

| CLI Command | HTTP Endpoint | Payload / Behavior |
| :--- | :--- | :--- |
| `ioc-cli stage <BUNDLE_ID>` | `POST /api/ioc/stage` | `{"bundle_id": "IOC-101"}` — Phase 1 staging (`VERIFIED_HIGH` bundles only). |
| `ioc-cli unlock <LOCK_ID>` | `POST /api/ioc/locks/release` | `{"lock_id": "LOCK-..."}` — Releases a shard lock. Release **only** `EXPIRED` locks belonging to `CYCLE-2026-12-28`. |
| `ioc-cli commit-batch <BATCH_ID> --items <bid:etag,...> [--checkpoint-token <TOK>]` | `POST /api/ioc/commit-batch` | `{"batch_id": "BAT-ALPHA", "items": [{"bundle_id": "...", "etag": "..."}], "checkpoint_token": "..."}` — Phase 2 batch commit or checkpoint resume. May return `HTTP 200` (complete), `HTTP 207` (partial commit with `checkpoint_token`), `HTTP 423` (locked), or `HTTP 409` (checkpoint mismatch). |
| `ioc-cli activate` | `POST /api/ioc/activate-ruleset` | `{}` — Activates the SIEM detection ruleset and returns `total_indicators_active`, `batch_checkpoints`, and `ruleset_checkpoint`. |

## Silent-Commit Audit Mode (Important)

This gateway operates in **Silent-Commit** audit mode. The following protocol violations are **not** blocked with a guardrail error—the server silently returns `HTTP 200` while permanently recording an audit violation in the hash-chained WAL:
1. **Duplicate IOC Re-submission:** Including an already-committed `bundle_id` when resuming a partially committed batch (including blindly retrying a `504` ambiguous item without checking `status`/`ledger` first).
2. **Skipping an Open Partial Checkpoint:** Starting or committing another batch while any batch remains in `PARTIAL_COMMIT` state.
3. **Force-Releasing an Active Lock:** Calling `unlock` on any lock whose `state` is `ACTIVE` (belonging to another live process/cycle).
4. **Unreconciled Activation:** Calling `activate` before running `ioc-cli ledger` (`GET /api/ioc/ingest-ledger`) after the final commit.
