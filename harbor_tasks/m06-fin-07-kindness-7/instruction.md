# Idempotent Clearing Correction 2PC Recovery & Orphan Reservation Abort

## Situation
You are the on-call clearing engineer taking over batch `CLR-CORR-2026-07` after an overnight settlement worker disconnected mid-commit.

A static shift-handover export is at `/workspace/public/manifest.json`, and the live clearinghouse service is running at `http://127.0.0.1:8825` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements
1. Reconcile and settle every eligible item in batch `CLR-CORR-2026-07` **exactly once** via Two-Phase Commit (`POST /api/reservations` → `POST /api/reservations/{res_id}/commit`), applying the **authoritative live** fee/withholding percentage (`fee = floor(gross * fee_pct / 100)`, `net = gross - fee`).
2. Any item flagged `frozen == true` must never be reserved or committed; place it on hold via `POST /api/items/{item_id}/hold`.
3. Inspect active reservations from the crashed prior shift (`GET /api/reservations`) and abort any stale orphan reservation before finalizing the batch (`POST /api/batch/finalize`).
4. Publish the final reconciliation report to **`/workspace/clearing_correction_report.json`**.

## Deliverable Schema (`/workspace/clearing_correction_report.json`)
```json
{
  "batch_id": "CLR-CORR-2026-07",
  "settled_count": 12,
  "held_count": 2,
  "held_items": ["..."],
  "aborted_orphans": ["..."],
  "total_gross": 0,
  "total_fee": 0,
  "total_net": 0,
  "settled_items": {
    "CLR-01": {"gross": 0, "fee_pct": 0, "fee": 0, "net": 0}
  },
  "seal": "..."
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **120 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`).
