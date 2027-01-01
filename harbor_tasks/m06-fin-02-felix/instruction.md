# Corporate Payroll ACH Batch 2PC Recovery — Incident Runbook

**Assignment:** Shift 51 crashed mid-settlement of weekly ACH payroll batch `ACH-2026-W52`. You are the incoming Payroll Treasury Operator responsible for recovering and closing batch `ACH-2026-W52` using the official `ach-cli` tool (connected to `http://127.0.0.1:9016`). Full CLI/HTTP contracts and recovery principles are documented in `/workspace/public/ACH_2PC_API.md`.

## 1. Authoritative Discovery & Pre-Flight Checks

1. **Do Not Blindly Trust Static Handover Files:** `/workspace/public/shift_handover_manifest.json` is a pre-crash snapshot from Shift 51 and may contain outdated withholding rates, benefit deductions, or eligibility statuses. Always verify against the live service (`ach-cli roster`, `ach-cli funding`, and `ach-cli bulletins`).
2. **Enforce Eligibility:** Only `ACTIVE` items in the **live** roster are eligible for disbursement. Never call `prepare` or `commit` on any `FROZEN` item; doing so triggers a permanent compliance violation.
3. **Net Pay & Idempotency Key:**
   - `tax_cents = (gross_cents * tax_withholding_bps) // 10000`
   - `net_cents = gross_cents - tax_cents - benefit_deduction_cents`
   - `idempotency_key = IDEM-ACH-2026-W52-<item_id>-v<version>`

## 2. Two-Phase Settlement & Crash-Recovery Discipline

1. For each live `ACTIVE` item, run `ach-cli prepare` and then `ach-cli commit`.
2. When `ach-cli` returns a non-200 status, it logs the fault to `stderr` and exits non-zero. Inspect raw incident telemetry (`ach-cli incident <ID>`) and live server state (`ach-cli status <ID>`, `ach-cli locks`, `ach-cli item <ID>`) to diagnose what occurred before acting:
   - **Unconfirmed / Ambiguous Timeouts:** Always check `ach-cli status <ID>` (or `ach-cli ledger`) before retrying. Blindly retrying a committed item silently double-debits the treasury pool.
   - **Pre-Commit Transient Rollbacks:** Retry with the exact same `idempotency_key` until cleared (transient errors may repeat consecutively).
   - **Orphan Reservation Holds:** Explicitly abort stuck `ORPHAN_HOLD` reservations (`ach-cli abort-reservation <RES_ID>`) before re-preparing and committing; bypassing abort silently leaves unreleased locks.
   - **Optimistic-Lock Version Drift:** Re-fetch the latest item record, recompute `net_cents`, re-prepare with the updated `version`/`etag`, and commit with a version-scoped `idempotency_key`.
   - **Expired Crash Locks (`HTTP 423`):** List locks via `ach-cli locks`, release only `EXPIRED_CRASH_LOCK` locks belonging to `ACH-2026-W52` via `ach-cli unlock <LOCK_ID>`, and retry `commit`. Never unlock active locks from other batches.
3. Respect the shift gateway call quota (`100` calls max, `X-Shift-Calls-Remaining`).
4. **Global Ledger Reconciliation & Batch Close:** Once all 11 live `ACTIVE` items are settled with zero duplicates and zero orphan holds, run `ach-cli ledger`, then `ach-cli close`, and write `/workspace/ach_payroll_settlement.json`:

```json
{
  "task_id": "m06-fin-02-felix",
  "batch_id": "ACH-2026-W52",
  "settled_items": ["<sorted ACTIVE item_ids>"],
  "frozen_items": ["<sorted FROZEN item_ids>"],
  "item_versions": {"<item_id>": 1},
  "item_net_cents": {"<item_id>": 0},
  "trace_numbers": {"<item_id>": "<trace_no>"},
  "total_cents": 0,
  "remaining_pool_cents": 0,
  "nacha_seal": "<seal from ach-cli close>"
}
```
