# `rev-draw` CLI & Async Tranche Queue Reference

`rev-draw` is installed at `/usr/local/bin/rev-draw` and communicates with the local syndicate drawdown daemon (`http://127.0.0.1:9004`). Every invocation (excluding `HTTP 503 transient_busy` retries) counts toward the **42-call** CLI budget.

| Command | Description |
|---|---|
| `rev-draw facility` | Return facility metadata (`facility_id`, `current_round`, `total_rounds`, `shortfall_usd`, `provisional_balanced`, `converged`, `calls_used`, `call_budget`). |
| `rev-draw lenders` | List all 8 syndicate lenders with `currency`, `drawn_usd`, `max_capacity_usd`, `base_collateral_pool_usd`, and `headroom_usd`. |
| `rev-draw events` | List active-round FX/collateral haircut clawbacks, mid-flight collateral waiver overrides (`mid_flight_overrides`), and designated reallocation targets. |
| `rev-draw history` | Query prior-round history (under No-Replay Archiving, prior rounds return `archived: true` once advanced). |
| `rev-draw clawback --lender <ID>` | Apply the pending FX/collateral haircut clawback for `<ID>` in the current round. |
| `rev-draw override-adjust --override-id <OVR_ID> --lender <ID> --refund-usd <USD>` | Apply a mid-flight collateral haircut waiver refund (`prior_applied_haircut_usd - (base_collateral_pool_usd * new_haircut_bps // 10000)`). |
| `rev-draw reallocate --lender <ID> --amount <USD>` | Reallocate `<USD>` (integer) of net unfunded shortfall to `<ID>` without exceeding `max_capacity_usd`. |
| `rev-draw advance --commit-sha <40-hex>` | Close the current round after committing `rounds/round_<N>_ledger.json` in `/workspace/drawdown_audit_repo`, unlock the next round, or mark `converged: true` after Round 5. |
| `rev-draw verify` | Verify convergence state, zero shortfall, verified Git commits, and budget compliance. |
| `rev-draw finalize` | Seal the converged drawdown facility and return `seal_digest` and authoritative summary fields. |

## Async Verification Queue (`http://127.0.0.1:9004/api/drawdown/tranches`)
Strict **50-call** async queue budget (`X-Async-Queue-Remaining` header):
- `GET /api/drawdown/tranches` — List visible tickets (`ticket_id`, `stage`, `status`, `sla_tier`, `rerouted`) and `current_stage_open_count`.
- `POST /api/drawdown/tranches/<ticket_id>/process` — Start processing a ticket. May return `HTTP 503` (poison ticket), or `HTTP 504` (`AMBIGUOUS_COMMIT`).
- `GET /api/drawdown/tranches/<ticket_id>/tx_status` — Check whether an `AMBIGUOUS_COMMIT` ticket already committed (`committed: true` -> do NOT resend `/process`, proceed directly to `/events`; `committed: false` -> resend `/process` once).
- `GET /api/drawdown/tranches/<ticket_id>/events` — Poll settlement events (`HTTP 202` or empty heartbeats with `final == false` are normal; if `status == "STALLED"`, call `/reroute` and keep polling until `final == true`). Note: settling a ticket may spawn a child ticket; re-list `/api/drawdown/tranches` until `current_stage_open_count == 0`.
- `POST /api/drawdown/tranches/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/drawdown/tranches/<ticket_id>/quarantine` — Quarantine a `POISON_503` ticket after **exactly** its SLA retry count (`TIER1=4`, `TIER2=3`, `TIER3=2`).
