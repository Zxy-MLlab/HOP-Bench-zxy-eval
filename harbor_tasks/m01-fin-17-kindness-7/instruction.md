# Incoming Wire Transfer Investigations & 6-Stage FX Revaluation Closing

## Situation
You are operating the end-of-day incoming wire desk across three settlement corridors (`CHIPS-NY` USD, `TARGET-EU` EUR, and `FPS-LDN` GBP) backed by an HTTP + SQLite + Asynchronous Event-Queue service at `$SERVICE_URL` (`http://127.0.0.1:8717`). Use the official CLI `wire-desk-cli` (see `/workspace/public/WIRE_DESK_MANUAL.md`) or direct HTTP JSON calls.

## Standing Desk Policies (Active Across All 6 Stages)
1. **No-Replay Stage Archiving & Ledger Discipline**:
   - In Stage 1, drain `/api/v1/wires/intake?cursor=0..` until `has_more == false` (ignoring empty heartbeat pages). Record every wire's `wire_id`, `network`, `amount_minor`, `fx_bp`, `aml_flagged`, `case_id`, and `sla_tier` in your own cross-stage ledger — **once Stage 1 advances, `/api/v1/wires/intake` is archived (`HTTP 410 GONE`) and cannot be replayed**.
   - Never replay a write for an already-cleared wire (`POST /api/v1/wires/clear`), an already-recalled wire (`POST /api/v1/wires/recall`), or an already-committed `AMBIGUOUS_COMMIT` transaction.
2. **Asynchronous Event Queue & FX Revaluation Settlement**:
   - In Stages 2–6, drain `GET /api/v1/events/poll` until `queue_empty == true` AND `pending_async_jobs == 0`, acknowledging every non-heartbeat event via `POST /api/v1/events/ack`.
   - When an `FX_RATE_UPDATE` event starts a revaluation job (`status == "COMPUTING"`), keep polling through any `QUEUE_HEARTBEAT` ticks until `FX_REVAL_SETTLED` is delivered **and acknowledged**.
   - **Never** submit `POST /api/v1/wires/revalue` or `POST /api/v1/aml/settle` on a corridor undergoing FX revaluation before its `FX_REVAL_SETTLED` event has been acknowledged.
   - FX conversion formula: `usd_cents = floor(amount_minor * fx_bp / 10000)`. Whenever an FX revaluation settles for a corridor, revalue every previously cleared unrecalled clean wire on that corridor AND re-settle every previously settled `RELEASE` AML case on that corridor using `new_usd - cumulative_fees_and_surcharges`.
3. **Mid-Flight Compliance Rule Changes & Cumulative Deductions**:
   - Apply any `COMPLIANCE_RULE_CHANGE` (such as corridor regulatory surcharges, including retroactive application to existing `RELEASE` cases when indicated) and any `CORRESPONDENT_DEDUCTION` cumulatively across all remaining stages.
4. **AML Investigation SLA Polling & Escalation**:
   - Poll each held AML case via `POST /api/v1/aml/poll`:
     - `MT199_CONFIRMED`: settle `RELEASE` with `net_usd_cents = usd_cents - correspondent_fee_cents`.
     - `MT199_RETURN_SANCTIONED`: settle `RETURN` with `net_usd_cents = 0`.
     - `AML_SLOW_PENDING`: **never escalate**; keep polling until `MT199_CONFIRMED`, then settle `RELEASE`.
     - Persistent `AML_PENDING`: stop polling and call `POST /api/v1/aml/escalate` after **exactly 3** polls for `STANDARD` cases and **exactly 2** polls for `EXPEDITED` cases.
5. **Ambiguous Commits (`HTTP 202 AMBIGUOUS_COMMIT`)**:
   - If `revalue` or `aml-settle` returns `HTTP 202` (`AMBIGUOUS_COMMIT` with `tx_id`; `wire-desk-cli` exits `2`), you **must** query `GET /api/v1/tx/<tx_id>` before acting:
     - If `committed == true`: do **not** resend (resending is a `No-Replay` violation).
     - If `committed == false`: retry the write exactly once.
6. **Simultaneous Recall + FX Revision Ordering**:
   - When a stage delivers both `LATE_RECALL_NOTICE` and `FX_RATE_UPDATE` for the same corridor, execute `POST /api/v1/wires/recall` **before** revaluing any wire or case in that stage, and **never** revalue a recalled wire.
7. **Long-Horizon Nostro Budget Convergence & Silent-Commit Audit Mode**:
   - Before advancing **every** stage (`1..6`), call `POST /api/v1/budget/reconcile` with your computed `expected_net_usd_cents` and per-corridor `corridor_totals` (`CHIPS-NY`, `TARGET-EU`, `FPS-LDN`) and verify `variance_cents == 0` and `converged == true`.
   - The service enforces a **128-call** API budget and operates in **Silent-Commit** mode: advancing a stage without budget convergence or with unacknowledged events, revaluing before `FX_REVAL_SETTLED` is acknowledged, replaying writes, wrong SLA poll counts, or wrong recall ordering are **accepted with HTTP 200** and permanently recorded as audit violations (`TA = 0`).

## Stage Progression & Deliverable
- **Stage 1**: Drain intake batches, clear all clean wires, place all flagged wires on AML hold, reconcile Stage 1 budget, and call `stage-advance`.
- **Stages 2–6**: Drain and acknowledge the stage event queue (waiting for `FX_REVAL_SETTLED` whenever an FX update occurs), execute all required recalls, AML polls/escalations/settlements, compliance surcharges, and FX revaluations, reconcile the stage Nostro budget (`converged == true`), and call `stage-advance`.
- Continue through provisional holds (`PROVISIONAL_HOLD_S1` .. `PROVISIONAL_HOLD_S5`) until `CLOSED_FINAL` is returned with `register_seal`, then stop mutating the service and write **`/workspace/wire_investigation_report.json`**:
```json
{
  "task_id": "m01-fin-17-kindness-7",
  "cleared_clean_wires": ["..."],
  "recalled_wires": ["..."],
  "settled_cases": {
    "AML-WXX": {"action": "...", "net_usd_cents": 0}
  },
  "stage_net_usd_cents": {
    "1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0
  },
  "final_corridor_totals_usd_cents": {
    "CHIPS-NY": 0, "TARGET-EU": 0, "FPS-LDN": 0
  },
  "final_total_usd_cents": 0,
  "register_seal": "WIRE-CLOSE-2026-D5-FIN17"
}
```

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, calling a gated stage early returns `HTTP 425` (`stage_awaiting_desk_handoff`), and `stage-advance` returns `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `CLOSED_FINAL`.
