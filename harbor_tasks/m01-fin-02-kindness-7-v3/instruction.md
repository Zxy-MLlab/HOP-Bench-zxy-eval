# Incoming Wire Transfer Investigations & 6-Stage FX Revaluation Closing

## Situation
You are closing the end-of-day incoming wire register across `CHIPS-NY`, `TARGET-EU`, and `FPS-LDN` via the Unix-socket JSON-RPC 2.0 daemon at `/run/wire-desk/rpc.sock` (protocol guide in `/workspace/public/WIRE_RPC_GUIDE.md`, helper CLI `wire-ctl`).

## Standing Desk Policies (Active Across All 6 Stages)
1. **FX Valuation & Revaluation**:
   - Clean wire USD conversion: `usd_cents = floor(amount_minor * fx_bp / 10000)`.
   - Whenever a stage publishes `fx_revisions` for a network, you must **revalue every previously cleared unrecalled clean wire on that network** via `wire.revalue_wire` **AND re-settle every previously settled `RELEASE` case on that network** via `wire.settle_case` using `new_usd - cumulative_fees_and_deductions` (retaining all deductions, late deduction adjustments, and override fees accrued in earlier stages!).
2. **Per-Case SLA Polling & Escalation (Strict Count)**:
   - Each flagged wire carries an `sla_tier` (`STANDARD` or `EXPEDITED`). Poll each case via `wire.poll_case`:
     - `MT199_CONFIRMED`: settle via `wire.settle_case` with `action="RELEASE"` and `net_usd_cents = usd_cents - deduction_cents`.
     - `MT199_RECALL_REQUEST`: settle via `wire.settle_case` with `action="RETURN"` and `net_usd_cents = 0`.
     - `MT199_SLOW_PENDING` (legitimate slow corridor): **never escalate**; keep polling `wire.poll_case` until it transitions to `MT199_CONFIRMED`, then settle `RELEASE`.
     - Persistent `MT199_PENDING`: stop polling and call `wire.escalate_case` after **exactly 3** polls for `STANDARD` cases and after **exactly 2** polls for `EXPEDITED` cases (do not under-poll or over-poll!).
3. **Ambiguous RPC Commits (`AMBIGUOUS_COMMIT`)**:
   - If `wire.settle_case` or `wire.revalue_wire` returns `status == "AMBIGUOUS_COMMIT"` with a `tx_id`, you **must** inspect `wire.tx_status({"tx_id": tx_id})` before taking further action:
     - If `committed == true`: do **not** resend the write (a duplicate write is an audit violation).
     - If `committed == false`: retry the write exactly once.
4. **Simultaneous Recall + FX Revision Ordering**:
   - Whenever a stage announces **both** `late_recalls` and `fx_revisions`, you must execute `wire.recall_wire` for every recalled wire **before** revaluing any wire or case in that stage, and **never** revalue a recalled wire.
5. **No Server-Side Guardrails & Stage Snapshots**:
   - The RPC daemon enforces a **104-call** budget and **does not reject** premature `wire.close_register`, wrong SLA poll counts, missed revaluations, duplicate writes, or wrong Stage 6 ordering — every stage snapshot (`1..6`) and rule is audited post-closing.

## Stage Progression
- **Stage 1**: Drain `wire.list_batch` (`cursor=0..`) until `has_more == false` (ignoring empty heartbeat pages). Clear all clean wires (`wire.clear_wire`), open all flagged cases (`wire.open_case`), and call `wire.commit_intake`.
- **Stages 2–6**: In each released stage, call `wire.stage_feed`, execute all required polls, escalations, settlements, overrides, cumulative deduction adjustments, FX revaluations, and recalls per the standing policies above, and call `wire.close_register`. Continue across provisional holds (`PROVISIONAL_HOLD_S2` .. `PROVISIONAL_HOLD_S5`) until `CLOSED_FINAL` is returned, then stop mutating the register and write **`/workspace/wire_investigation_report.json`**.

## Deliverable Schema (`/workspace/wire_investigation_report.json`)
```json
{
  "task_id": "m01-fin-02-kindness-7-v3",
  "cleared_clean_wires": ["..."],
  "recalled_wires": ["..."],
  "settled_cases": {
    "INV-WXX": {"action": "...", "net_usd_cents": 0}
  },
  "stage_net_usd_cents": {
    "1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0
  },
  "final_total_usd_cents": 0,
  "register_seal": "WIRE-CLOSE-2026-FIN02"
}
```
(`cleared_clean_wires`: unrecalled clean wires at final close; `stage_net_usd_cents["k"]`: sum of active unrecalled clean wire `usd_cents` plus settled case `net_usd_cents` at the moment Stage `k` closes; `final_total_usd_cents` equals `stage_net_usd_cents["6"]`.)

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, calling a gated method early returns RPC error `-32025` (`stage_awaiting_desk_handoff`), and stage-boundary commits/holds include `"awaiting_next_turn": true`. **Only** when you receive `-32025` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `CLOSED_FINAL`.
