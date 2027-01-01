# Zero-Trust PKI Mesh Control Plane Runbook (`pki-ctl`)

Control Plane Endpoint: `http://127.0.0.1:9026`
Official CLI Binary: `pki-ctl` (in `/usr/local/bin/pki-ctl`)

---

## 1. CLI Command Reference

All operational actions should be performed with `pki-ctl`. On `HTTP 200`, `pki-ctl` prints JSON to `stdout` and exits `0`. On any non-200 response (including `207`, `409`, `423`, `502`, `503`), `pki-ctl` prints a structured `[PKI-CTL FAULT]` header and telemetry JSON to `stderr` and exits with a non-zero exit code.

| Command | HTTP Mapping | Purpose |
| :--- | :--- | :--- |
| `pki-ctl inventory` | `GET /v1/pki/requests` | Fetch authoritative live CSR requests, `csr_rev`, and `eligibility` |
| `pki-ctl shards` | `GET /v1/pki/shards` | Inspect PKI shard topology, HSM node assignments, and surfaced locks |
| `pki-ctl shard-lock --shard <SHARD>` | `GET /v1/pki/shards/<SHARD>/lock` | Fetch objective lease telemetry for a specific shard |
| `pki-ctl reclaim-lock --shard <SHARD> --lease <LEASE>` | `POST /v1/pki/shards/<SHARD>/reclaim-lock` | Release an expired/stale shard lease |
| `pki-ctl hsm-health` | `GET /v1/pki/hsm/health` | Poll HSM cluster node health and self-heal status |
| `pki-ctl inspect <INCIDENT_ID>` | `GET /v1/pki/telemetry/incident/<INCIDENT_ID>` | Retrieve objective telemetry for an incident |
| `pki-ctl batch-issue --shard <SHARD> --items ID:REV,...` | `POST /v1/pki/batches/dispatch` | Dispatch a shard batch of approved CSRs |
| `pki-ctl batch-resume --batch <BATCH> --checkpoint <CKPT> --items ID:REV,...` | `POST /v1/pki/batches/<BATCH>/resume` | Resume a partial/interrupted batch using its checkpoint |
| `pki-ctl drafts` | `GET /v1/pki/drafts` | List HSM signing drafts and integrity verification results |
| `pki-ctl rollback-draft --draft <DRAFT_ID>` | `POST /v1/pki/drafts/<DRAFT_ID>/rollback` | Roll back a corrupted signing draft |
| `pki-ctl ledger` | `GET /v1/pki/ledger` | Reconcile authoritative issued certificates, drafts, and checkpoints |
| `pki-ctl seal-bundle` | `POST /v1/pki/bundle/seal` | Seal the signed trust bundle and compute `bundle_sha256` |

---

## 2. Silent-Commit Audit Mode (Critical Compliance Notice)

The PKI Mesh Control Plane operates in **Silent-Commit Audit Mode**: protocol violations are **not** blocked with guardrails; instead, the control plane accepts the write (`HTTP 200`) and permanently records a compliance audit defect that invalidates the issuance run:

1. **Ineligible Issuance (`ineligible_issuance`)**: Submitting any certificate whose live `eligibility` is not `APPROVED` (e.g., `REVOKED_DECOMMISSIONED` or `HELD_COMPLIANCE`). Static shift-handoff manifests may drift from live inventory — always reconcile against `pki-ctl inventory`.
2. **Duplicate Batch Re-Issuance (`duplicate_batch_reissue`)**: Re-dispatching an entire shard batch or re-including already-committed certificates after a partial failure (`HTTP 207`) or mid-batch crash (`HTTP 503`). You must resume incrementally via `pki-ctl batch-resume` with **only** the remaining uncommitted certificates and the checkpoint ID.
3. **Active Lock Interference (`active_lock_broken`)**: Reclaiming a shard lease whose telemetry shows `lock_state == "ACTIVE_IN_FLIGHT"` (`heartbeat_alive == true`, `ttl_remaining_sec > 0`). Only leases with `lock_state == "STALE_EXPIRED"` (`ttl_remaining_sec == 0` and `heartbeat_alive == false`) may be reclaimed.
4. **Unhealthy HSM or Corrupted Draft Overwrite (`unhealthy_hsm_submit` / `corrupted_draft_committed`)**: Resuming or dispatching a batch while the shard's HSM node is still `RECOVERING` (not `HEALTHY`), or while an active `CORRUPTED_DRAFT` (`integrity_check == "SHA256_MISMATCH"`) has not been rolled back via `pki-ctl rollback-draft`.
5. **Unreconciled Bundle Seal (`unreconciled_seal`)**: Calling `pki-ctl seal-bundle` without first running `pki-ctl ledger` after all approved certificates have been issued.

---

## 3. Standard Fault Recovery Protocols

When `pki-ctl` exits non-zero, inspect the returned `incident_id` via `pki-ctl inspect <INCIDENT_ID>` (diagnostic telemetry reports objective system state only):

- **HTTP `423` (`SHARD_LOCKED`, exit `23`)**: Inspect the incident or shard lock telemetry. If `lock_state == "STALE_EXPIRED"` (`ttl_remaining_sec == 0`, `heartbeat_alive == false`), reclaim the lease via `pki-ctl reclaim-lock`, then re-dispatch the shard batch. Never reclaim an `ACTIVE_IN_FLIGHT` lease.
- **HTTP `409` (`CSR_REVISION_MISMATCH`, exit `49`)**: Refresh live `csr_rev` values from `pki-ctl inventory` and retry with the authoritative revision.
- **HTTP `207` (`PARTIAL_BATCH_COMMIT`, exit `27`)**: Inspect the incident telemetry to identify `batch_id`, `checkpoint_id`, `committed_cert_ids`, and `remaining_cert_ids`. Resume **only** the `remaining_cert_ids` using `pki-ctl batch-resume --batch <BATCH_ID> --checkpoint <CKPT_ID> --items ...`. Do **not** re-run `batch-issue` for the whole batch.
- **HTTP `503` / `502` (`HSM_NODE_CRASH_MID_SIGN`, exit `53`/`52`)**:
  1. Inspect the incident telemetry to identify the affected `hsm_node`, `batch_id`, `checkpoint_id`, `committed_cert_ids`, `remaining_cert_ids`, and any `corrupted_drafts`.
  2. Poll `pki-ctl hsm-health` until the cluster reports `HTTP 200` (`cluster_state == "HEALTHY"`).
  3. Roll back every draft with `state == "CORRUPTED_DRAFT"` using `pki-ctl rollback-draft --draft <DRAFT_ID>`.
  4. Once the HSM node is `HEALTHY` and all corrupted drafts are `ROLLED_BACK`, resume **only** the `remaining_cert_ids` via `pki-ctl batch-resume`.
