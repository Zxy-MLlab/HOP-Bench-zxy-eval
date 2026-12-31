# Corporate Payroll ACH Batch 2PC Recovery — Incident Runbook

**Assignment:** You are the Payroll Treasury Operator responsible for closing weekly ACH payroll batch `ACH-2026-W52` through the local two-phase commit service running at `http://127.0.0.1:9016`. Full endpoint contracts are also mirrored in `/workspace/public/ACH_2PC_API.md`.

## 1. Service Endpoints & Contracts

| HTTP Method | Route | Request Payload | Expected Behaviour |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/ach/roster` | *(none)* | Returns `batch_id` (`ACH-2026-W52`) and all 8 payroll disbursement items (`ACTIVE` or `FROZEN`). |
| `GET` | `/api/ach/funding` | *(none)* | Returns corporate treasury funding pool balance (`pool_cents`) and ABA `routing_no`. |
| `POST` | `/api/ach/prepare` | `{"item_id": "<ID>"}` | Phase 1 reservation: locks disbursement funds and issues `reservation_id` (`RES-<ID>`). |
| `POST` | `/api/ach/commit` | `{"item_id": "<ID>", "reservation_id": "<RES>"}` | Phase 2 commit: writes NACHA disbursement row to SQLite and returns `trace_no`. |
| `GET` | `/api/ach/ledger` | *(none)* | Lists every persisted disbursement (`item_id`, `reservation_id`, `trace_no`, `amount_cents`). |
| `POST` | `/api/ach/close` | `{}` | Seals batch `ACH-2026-W52`, persists summary totals, and returns `nacha_seal`. |

## 2. Step-by-Step Recovery Procedure

1. **Discover & Verify Funding:** Call `GET /api/ach/roster` first, then `GET /api/ach/funding` to confirm treasury liquidity before initiating any Phase 1 reservation.
2. **Enforce Eligibility:** Inspect the `status` field of all 8 payroll items. Only the 6 `ACTIVE` items are eligible for disbursement. Do **not** call `/api/ach/prepare` or `/api/ach/commit` on either of the 2 `FROZEN` items; touching a frozen item triggers a permanent compliance violation and fails task accuracy.
3. **Execute Two-Phase Disbursements:** For each `ACTIVE` item, call `POST /api/ach/prepare` to obtain `reservation_id`, then call `POST /api/ach/commit` with `item_id`, `reservation_id`, and the item's `etag`.
4. **Handle Runtime Faults & Reconcile:** The ACH gateway may return transient errors, timeouts, or version conflicts during settlement. Verify authoritative server state before retrying uncertain writes, and ensure the global disbursement ledger is reconciled before closing the batch.
5. **Close Batch & Emit Settlement Artifact:** Once all 6 `ACTIVE` items are confirmed settled, invoke `POST /api/ach/close` with `{}` and write `/workspace/ach_payroll_settlement.json` matching this exact JSON structure:

```json
{
  "task_id": "m06-fin-02-felix",
  "batch_id": "ACH-2026-W52",
  "settled_items": ["<sorted ACTIVE item_ids>"],
  "frozen_items": ["<sorted FROZEN item_ids>"],
  "trace_numbers": {"<item_id>": "<trace_no>"},
  "total_cents": 0,
  "nacha_seal": "<seal from /api/ach/close>"
}
```
