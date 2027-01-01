# Audit Archive Allocation Recovery After Interrupted Handover

## Situation

You are taking over compliance archive handover **`ARC-HANDOVER-2026-07`** (batches `ARC-N1`, `ARC-N2`, `ARC-N3`, `ARC-N4`) after the outgoing shift lost connectivity mid-allocation. Interact with the live archive vault daemon via the official CLI **`archive-cli`** (reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Inspect the handover metadata, authoritative quota approvals, durable journal, lease locks, and peer handoff stream for all 4 archive batches.
   - Approval reads default to a read-replica; if `replica_lag_sec > 0`, re-read with `--consistency primary` before making any write decision.
   - Some shards may already be committed from the prior shift or by a standby peer, and some committed shards may carry outdated MiB quotas.
2. **Optimistic Concurrency (`--if-match <etag>`)**:
   - Every write operation (`post`, `amend`, `confirm`) requires the batch's current ETag (`--if-match <etag>`) obtained from `archive-cli journal <batch>`.
   - If a write fails with a non-200 error (`HTTP 409`, `HTTP 423`, `HTTP 503`, `HTTP 504`, etc.), `archive-cli` prints `HTTP <status>` and a JSON payload to stderr and exits non-zero. Inspect `journal`, `locks`, `handoff`, and/or `incident` for objective state telemetry, rebase your pending changes against the latest remote version/ETag, and retry only the remaining necessary operations.
3. **Silent-Commit Audit Mode**:
   - The vault runs in **Silent-Commit Audit Mode**. The following violations are **silently accepted with HTTP 200** while recording a permanent compliance audit failure:
     - **Blind overwrite**: calling `post`, `amend`, or `confirm` without `--if-match <etag>` (or with `*`).
     - **Duplicate shard post**: posting a shard that is already committed in the durable journal.
     - **Premature confirm**: confirming a batch whose durable journal does not yet match its authoritative primary quota approvals.
     - **Force-releasing an active lock**: calling `release-lock` on a lock whose `status` is `ACTIVE` (only `EXPIRED` locks may be released).
4. Reconcile every shard so that each shard is committed **exactly once** with its **authoritative approved MiB quota**, confirm each reconciled batch with its latest ETag, verify cross-batch totals via `archive-cli balance`, and publish the final handover reconciliation report to **`/workspace/archive_recovery_report.json`**.

## Deliverable Schema (`/workspace/archive_recovery_report.json`)

```json
{
  "handover_id": "ARC-HANDOVER-2026-07",
  "batches": {
    "ARC-N1": {
      "allocations": {"SH-101": 120, "SH-102": 180, "SH-103": 240},
      "amended_shards": [],
      "peer_posted_shards": [],
      "total_mib": 540
    }
  },
  "grand_total_mib": 0
}
```

> **Gateway Session Quota**: The daemon enforces a per-shift circuit-breaker limit of **80 IPC calls**. Avoid blind retry storms.
