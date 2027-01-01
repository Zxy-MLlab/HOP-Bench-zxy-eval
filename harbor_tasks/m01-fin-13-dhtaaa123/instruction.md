# CAT-2026-ATL-13 — Reinsurance Layer Settlement Dispatch

Official CLI: `/usr/local/bin/cat-reins` (Unix Domain Socket JSON-RPC; reference: `/workspace/public/CAT_REINS_CLI.md`).
Session call budget: **75 calls** (excluding `health` and `425` host-gate responses).

## Objective
Dispatch and reconcile the Atlantic hurricane catastrophe excess-of-loss (XoL) reinsurance tower across eight treaties (`TRT-A1`..`TRT-D2`) through **five asynchronously gated settlement waves** (`Wave 1`..`Wave 5`) until `cat-reins advance` reports `converged: true`, then seal the ledger once and write the authoritative closing JSON verbatim to `/workspace/cat_reins_settlement.json`.

## Standing Operating Rules (Read Carefully)
1. **Silent-Commit Audit Mode**:
   When `silent_commit_mode` is active, the settlement engine does **not** reject invalid mutating commits with `400/409` guardrails. Instead, any of the following violations is **silently accepted with `code 200` (`mode: "silent_commit"`)** and permanently logged as a fatal audit defect:
   - Mutating (`clawback`, `reverse`, `topup`, `retro-quarantine`, `advance`, `close`) before the current wave's actuarial gate is `CLEARED`, or with a missing/invalid `clearance_token`.
   - Replaying any already-applied voucher, recall, top-up, quarantine, advance, or close, or submitting with the wrong wave number (`No-Replay`).
   - Supplying an incorrect `--amount-usd` on `reverse` or `topup`, or breaching a treaty's `effective_cap_usd` (note: mid-course rule revisions may lower the Layer-1 cap).
   - Quarantining a failing retrocession confirmation ticket before or after **exactly** `sla_retries` (`3`) `503` failures.
   - Advancing a wave while pending clawbacks, recalls, top-ups, open retro tickets, or a non-zero `residual_gap_usd` remain.
   - Calling `close` prematurely before `converged == true` (including during Wave 4's `provisional_balanced` / `interim_audit_freeze` window!).

2. **Cross-Wave No-Replay Archiving**:
   Advancing from Wave `W` to Wave `W+1` permanently archives Wave `W`'s detailed notices (`cat-reins notices --wave W` returns `archived: true` with empty lists). Later waves may issue retroactive **recalls** referencing prior-wave `voucher_id`s without repeating their historical amounts. Maintain your own cross-wave ledger of every applied `(voucher_id, treaty_id, clawback_usd)` across turns so you can pass the exact `--amount-usd` to `cat-reins reverse`.

3. **Asynchronous Actuarial Gate Polling & Feed Rerouting**:
   In each wave:
   - Inspect `cat-reins status` (and `cat-reins treaties` initially) to obtain `active_gate_id` and current XoL target/caps.
   - Poll `cat-reins gate-poll --gate <GATE_ID>` until `status == "CLEARED"` and save the returned `clearance_token`.
     - Exit code `22` (`code 202`, `gate_pending` on `stderr`) means actuarial review is still in progress — keep polling.
     - If `status == "STALLED_FEED"`, call `cat-reins gate-reroute --gate <GATE_ID>` and resume polling until `CLEARED`.

4. **Per-Wave Execution Sequence**:
   - After the wave's actuarial gate is `CLEARED`, call `cat-reins notices` to inspect `clawbacks`, `recalls`, `topup_directives`, and `retro_tickets` (plus any `xol_attachment_usd`, `target_ceded_usd`, or `l1_treaty_cap_usd` changes).
   - Execute all pending `recalls` (`cat-reins reverse`), all pending `clawbacks` (`cat-reins clawback`), all `topup_directives` (`cat-reins topup`), and any open `retro_tickets` (`cat-reins retro-confirm` until `attempts == sla_retries`, then `cat-reins retro-quarantine`).
   - Call `cat-reins advance --token <TOK>`. If it returns `503` (`exit 53`, `transient_actuarial_lock`), retry immediately.
   - **Premature Stop Trap**: Do **not** treat `provisional_balanced: true` or `interim_audit_freeze: true` as final convergence; only `converged: true` after Wave 5 authorizes `cat-reins check` -> `cat-reins close --token <W5_TOK>`.

5. **Multi-Turn Host Stage Gating (`code 425`, exit `42`)**:
   Under host-controlled asynchronous stage gating, probing the next wave before the host releases the desk handoff prints `code: 425` (`awaiting_next_turn: true`) to `stderr` and exits `42`. **Only** when you observe `code 425` (`awaiting_next_turn: true`) should you end your current turn cleanly and wait for the next desk notice in this same session.
