# Audit Archive Allocation Recovery After Interrupted Handover

## Situation

You are taking over compliance archive handover **`ARC-HANDOVER-2026-07`** (batches `ARC-N1`, `ARC-N2`, `ARC-N3`, `ARC-N4`) after the outgoing shift lost connectivity mid-allocation. The live archive vault API is running at `http://127.0.0.1:8789` (reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Inspect the durable journal and authoritative quota approvals for all 4 archive batches. Some shards may already be committed from the prior shift or by a standby peer, and some committed shards may carry stale MiB amounts.
2. Reconcile every shard so that each shard is committed **exactly once** with its **authoritative approved MiB quota** — never double-post an already committed shard, never act on stale/queued handoff records, and handle transient throttling, partial writes, and concurrent peer conflicts safely.
3. Confirm each reconciled batch, verify cross-batch balance, and publish the final handover reconciliation report to **`/workspace/archive_recovery_report.json`**.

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

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **70 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
