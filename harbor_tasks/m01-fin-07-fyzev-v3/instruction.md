# Carbon Quota Return Reopening & 6-Stage Vintage Registry Settlement (Git Workflow)

## Operational Context
You are reconciling 12 carbon credit vintage lots across `EU-ETS`, `VCS-INTL`, and `GOLD-STD` using the Git Smart-HTTP bare repository at `http://127.0.0.1:8797/registry.git` and its control endpoints at `http://127.0.0.1:8797/api/registry/*` (guide in `/workspace/public/CARBON_GIT_GUIDE.md`).

## Standing Registry Policies (Active Across All 6 Stages)
1. **Valuation Formula**:
   - Standard lot: `net_tonnes = floor(gross_tonnes * (10000 - haircut_bp) / 10000)` using the **latest** `rules/haircut_table.json` in `origin/main`.
   - Active `override_haircut_bp` replaces `haircut_bp` until explicitly lifted.
   - Active compliance `penalty_bp` **adds** to the vintage haircut (`effective_bp = haircut_bp + penalty_bp`) until explicitly waived.
2. **SLA-Tiered Lot Attestation (Exact Counts)**:
   - Whenever an amendment lists `attest_requests` (`{"lot_id": ..., "tier": "STANDARD"|"EXPEDITED"}`), call `POST /api/registry/attest/{lot_id}`:
     - `HTTP 202 PENDING_ATTEST` (slow channel): keep polling until `HTTP 200 ATTESTED` (lot remains active).
     - Persistent `HTTP 503 ATTEST_UNAVAILABLE`: stop polling after **exactly 3** attempts for `STANDARD` and after **exactly 2** attempts for `EXPEDITED` (do not under-poll or over-poll!), and place that lot into `audit_hold_lots` (excluded from `active_lots` until cleared in a later stage).
3. **Ambiguous Confirmations (`HTTP 202 AMBIGUOUS_CONFIRM`)**:
   - If any `/stage*-confirm` returns `HTTP 202 AMBIGUOUS_CONFIRM` with `tx_id`, you **must** query `GET /api/registry/tx/{tx_id}`:
     - If `committed == true`: do **not** resend the confirm (duplicate confirm is an audit violation); respect `awaiting_next_turn` if present.
     - If `committed == false`: retry the confirm call exactly once.
4. **Provisional Tag Lifecycle**:
   - Whenever an amendment specifies `provisional_tag` or `replace_provisional_tag: {"delete": old, "create": new}`, you **must** delete the obsolete remote tag (`git push origin :refs/tags/<old>`) and push the new tag (`git push origin refs/tags/<new>`) **before** confirming that stage.
5. **Portfolio Cap Truncation (`rules/cap_policy.json`)**:
   - When `apply_cap_policy == true`, read `rules/cap_policy.json`. If the sum of uncapped active `net_tonnes` exceeds `max_grand_total_tonnes`, truncate active lots in ascending `(net_tonnes, lot_id)` order (`lowest_net_tonnes_first`) until `sum(active_lots.values()) == max_grand_total_tonnes`.
6. **Zero Server-Side Guardrails**:
   - Control endpoints **do not reject** missing submissions, stale haircut tables, wrong attestation retry counts, duplicate confirms, or uncleaned tags with `409` — all 6 branch commits, tag snapshots at every stage, and the final report are audited post-closing.

## Stage Progression
- **Stage 1**: Clone `http://127.0.0.1:8797/registry.git` into `/workspace/registry`, compute Stage 1 `active_lots` and `registry_totals`, commit `submissions/stage1_settlement.json`, push `HEAD:refs/heads/stage1`, and call `POST /api/registry/stage1-confirm`.
- **Stages 2–5**: For each stage `k` (`2..5`), call `POST /api/registry/publish-r{k}`, `git pull origin main`, apply all amendments (`reopen_notice_r2.json`, `haircut_shock_r3.json`, `mid_audit_r4.json`, `reinstatement_r5.json`) and any updated `rules/haircut_table.json`, commit `submissions/stage{k}_reconciliation.json` (or `submissions/stage3_provisional.json` for Stage 3), push `HEAD:refs/heads/stage{k}`, apply any required tag creation/deletion, and call `POST /api/registry/stage{k}-confirm`.
- **Stage 6**: Call `POST /api/registry/publish-r6`, `git pull origin main`, apply `amendments/final_cap_r6.json` and `rules/cap_policy.json`, commit `submissions/final_settlement.json`, push `HEAD:refs/heads/final`, delete remote `settlement-provisional-s5`, push tag `settlement-final`, call `POST /api/registry/finalize`, and write **`/workspace/carbon_settlement_report.json`**.

## Deliverable Schema (`/workspace/carbon_settlement_report.json`)
```json
{
  "task_id": "m01-fin-07-fyzev-v3",
  "final_active_lots": {"LOT-01": 0},
  "retired_lots": ["..."],
  "registry_totals_tonnes": {"EU-ETS": 0, "GOLD-STD": 0, "VCS-INTL": 0},
  "stage_grand_totals_tonnes": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0},
  "grand_total_tonnes": 0,
  "final_tag": "settlement-final",
  "registry_seal": "CARBON-GIT-2026-FIN07"
}
```

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, calling `/publish-r2`..`/publish-r6` early returns `HTTP 425 Too Early`, and stage confirmations (or `/api/registry/tx/{tx_id}`) include `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `FINALIZED`.
