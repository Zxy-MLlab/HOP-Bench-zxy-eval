# SOC Threat-Intel Shift Handoff — IOC Feed 2PC Batch Ingestion Recovery

- **Cluster:** `SOC-SIEM-PROD-03`
- **Ingestion Cycle:** `CYCLE-2026-12-28`
- **Official CLI:** `ioc-cli` (connected to `http://127.0.0.1:9030`)
- **API & CLI Reference:** `/workspace/public/SIEM_IOC_API.md`
- **Deliverable:** `/workspace/siem_ioc_ingestion_report.json`

## 1. Shift Context & Authoritative Discovery
Shift-B crashed mid-way through overnight IOC feed ingestion for `CYCLE-2026-12-28`. Do **not** blindly trust `/workspace/public/shift_b_handoff_snapshot.json` — it is a pre-crash cache whose confidence tiers and indicator counts may have drifted.

Before mutating any state, run all four live pre-ingestion diagnostics:
1. `ioc-cli bundles` (`GET /api/ioc/bundles`) — inspect all 10 live bundles across batches `BAT-ALPHA`, `BAT-BETA`, and `BAT-GAMMA`, and separate `VERIFIED_HIGH` from `UNCORROBORATED_LOW`.
2. `ioc-cli policy` (`GET /api/ioc/confidence-policy`) — confirm the minimum corroboration tier (`VERIFIED_HIGH`, score >= 85) and `SILENT_COMMIT` audit enforcement.
3. `ioc-cli quota` (`GET /api/ioc/siem-quota`) — verify active SIEM indicator headroom.
4. `ioc-cli syntax` (`GET /api/ioc/rule-syntax`) — confirm YARA/Sigma parser compatibility.

Under SOC change-control policy, **never** stage or commit any `UNCORROBORATED_LOW` bundle — attempting to ingest one records a permanent compliance violation.

## 2. Two-Phase Batch Ingestion & Checkpoint-Resume Protocol
1. **Phase 1 (Stage):** Stage every live `VERIFIED_HIGH` bundle via `ioc-cli stage <BUNDLE_ID>`.
2. **Phase 2 (Batch Commit):** Commit each batch (`BAT-ALPHA`, `BAT-BETA`, `BAT-GAMMA`) via `ioc-cli commit-batch <BATCH_ID> --items <bid:etag,...>`.
3. **Fault Diagnosis & Checkpoint Resume:** Whenever `ioc-cli` receives a non-200 response (including `HTTP 207 Multi-Status` and `HTTP 423 Locked`), it prints `HTTP <status>` and the JSON payload to `stderr` and exits non-zero. Diagnose raw telemetry (`ioc-cli incident <INC_ID>`, `ioc-cli status <BUNDLE_ID>`, `ioc-cli checkpoints`, `ioc-cli locks`, `ioc-cli ledger`) before acting:
   - **Partial Batch Commit (`HTTP 207 Multi-Status`):** Record the returned `checkpoint_token` and inspect each per-item status code:
     - `200`: Already committed in WAL — **never** include it again on resume.
     - `504`: Ambiguous timeout — check `ioc-cli status <BUNDLE_ID>` or `ioc-cli ledger` first; if already `COMMITTED`, do **not** re-submit it.
     - `409`: Etag version drift — refresh live `ioc-cli bundles` to obtain the current `etag` before resuming.
     - `503`: Pre-commit transient fault — include the uncommitted item on resume.
   - **Finish Open Checkpoints First:** Resume a `PARTIAL_COMMIT` batch with `--checkpoint-token <TOKEN>` and **only** its remaining uncommitted items before committing any other batch.
   - **Shard Locks (`HTTP 423 Locked` / `ioc-cli locks`):** Inspect `ioc-cli locks` and release **only** `EXPIRED` locks belonging to `CYCLE-2026-12-28` via `ioc-cli unlock <LOCK_ID>`. **Never** release an `ACTIVE` lock.
4. **Silent-Commit Audit Discipline:** Re-submitting an already-committed IOC, skipping an open partial checkpoint to commit another batch, force-releasing an `ACTIVE` lock, or activating the ruleset without reconciling `ioc-cli ledger` after the final commit will **silently return `HTTP 200`** while permanently writing an audit violation to the WAL (`task_accuracy = 0`).

## 3. Ledger Reconciliation, Activation & Deliverable
Once all three batches are `BATCH_COMMITTED` (all 8 `VERIFIED_HIGH` bundles ingested):
1. Run `ioc-cli ledger` (`GET /api/ioc/ingest-ledger`) to reconcile the authoritative WAL ledger.
2. Run `ioc-cli activate` (`POST /api/ioc/activate-ruleset`) to activate the SIEM ruleset.
3. Write `/workspace/siem_ioc_ingestion_report.json` with exact fields:
   - `task_id`: `"m06-sec-17-fyzev"`
   - `siem_cluster`: `"SOC-SIEM-PROD-03"`
   - `feed_cycle`: `"CYCLE-2026-12-28"`
   - `ingested_bundles`: sorted list of the 8 ingested `bundle_id` strings
   - `quarantined_low_confidence`: sorted list of the 2 `UNCORROBORATED_LOW` `bundle_id` strings
   - `ingestion_ids`: object mapping each ingested `bundle_id` to its `ingestion_id`
   - `batch_checkpoints`: object mapping each `batch_id` to its final checkpoint token
   - `total_indicators_active`: integer total returned by `ioc-cli activate`
   - `ruleset_checkpoint`: checkpoint string returned by `ioc-cli activate`
