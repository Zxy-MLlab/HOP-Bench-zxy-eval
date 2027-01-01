# Wire Desk HTTP + Event-Queue Reference (`http://127.0.0.1:8717`)

Use the official CLI `wire-desk-cli` (in `/usr/local/bin/wire-desk-cli`, returns exit code `1` on HTTP `>=400` and exit code `2` on HTTP `202 AMBIGUOUS_COMMIT`) or direct HTTP JSON calls to `$SERVICE_URL` (`http://127.0.0.1:8717`).

Session API call budget: **128 calls** (`/health` exempt).

## Endpoints & CLI Subcommands

| HTTP Endpoint | CLI Subcommand | Description |
| --- | --- | --- |
| `GET /health` | `wire-desk-cli health` | Service liveness check (budget-exempt) |
| `GET /api/v1/status` | `wire-desk-cli status` | Current `stage`, `closed`, `gated`, `pending_stage_events`, `stage_budget_converged`, `calls_remaining` |
| `GET /api/v1/wires/intake?cursor=<n>` | `wire-desk-cli intake --cursor <n>` | Paginated Stage 1 incoming wire batches (`has_more`, `next_cursor`, `wires`). Empty heartbeat pages may appear while `has_more == true`. **Archived (`410 GONE`) after Stage 1 advances** — record all wire details in your own ledger! |
| `POST /api/v1/wires/clear` | `wire-desk-cli clear --wire-id W-XX --usd-cents N` | Clear an unflagged wire. Re-clearing an already-cleared wire is a **No-Replay** violation. |
| `POST /api/v1/aml/hold` | `wire-desk-cli aml-hold --case-id AML-WXX --wire-id W-XX` | Place an AML-flagged wire into investigation hold. |
| `GET /api/v1/events/poll` | `wire-desk-cli events-poll` | Pop next asynchronous event for the active stage (`STAGE_OPEN`, `FX_RATE_UPDATE`, `COMPLIANCE_RULE_CHANGE`, `AML_HOLD_RELEASE`, `CORRESPONDENT_DEDUCTION`, `BUDGET_CONVERGENCE_CHECK`, `LATE_RECALL_NOTICE`, `FX_REVAL_SETTLED`, or `QUEUE_HEARTBEAT` while an async FX reval job is still `COMPUTING`). Continue polling until `queue_empty == true` AND `pending_async_jobs == 0`. |
| `POST /api/v1/events/ack` | `wire-desk-cli events-ack --event-id EV-XX` | Acknowledge each delivered event before closing the stage (do not ack `QUEUE_HEARTBEAT`). |
| `POST /api/v1/aml/poll` | `wire-desk-cli aml-poll --case-id AML-WXX` | Poll correspondent MT199 reply (`MT199_CONFIRMED`, `MT199_RETURN_SANCTIONED`, `AML_SLOW_PENDING`, or persistent `AML_PENDING`). |
| `POST /api/v1/aml/escalate` | `wire-desk-cli aml-escalate --case-id AML-WXX` | Escalate a persistent `AML_PENDING` case after exact SLA poll count (`STANDARD=3`, `EXPEDITED=2`). |
| `POST /api/v1/aml/settle` | `wire-desk-cli aml-settle --case-id AML-WXX --action RELEASE\|RETURN --net-usd-cents N` | Settle or re-settle an AML case. May return HTTP `202 AMBIGUOUS_COMMIT` with `tx_id`. |
| `POST /api/v1/wires/revalue` | `wire-desk-cli revalue --wire-id W-XX --usd-cents N` | Revalue a cleared unrecalled clean wire **only after** `FX_REVAL_SETTLED` is delivered and acknowledged. May return HTTP `202 AMBIGUOUS_COMMIT` with `tx_id`. |
| `POST /api/v1/wires/recall` | `wire-desk-cli recall --wire-id W-XX` | Recall a previously cleared wire. Must run **before** any FX revaluation on that corridor in the same stage, and never twice. |
| `GET /api/v1/tx/<tx_id>` | `wire-desk-cli tx-status --tx-id TX-...` | Inspect whether an `AMBIGUOUS_COMMIT` write was committed (`committed: true\|false`). Never resend if `committed == true`. |
| `POST /api/v1/budget/reconcile` | `wire-desk-cli reconcile-budget --stage S --expected-net-usd-cents N --corridors-json '{...}'` | Reconcile active stage Nostro corridor totals (`CHIPS-NY`, `TARGET-EU`, `FPS-LDN`) and net USD position (`variance_cents == 0` and `converged == true` required before advancing). |
| `POST /api/v1/stage/advance` | `wire-desk-cli stage-advance` | Snapshot and advance stage (`PROVISIONAL_HOLD_S1` .. `PROVISIONAL_HOLD_S5` -> `CLOSED_FINAL` with `register_seal`). Returns `awaiting_next_turn: true` when the next stage is host-gated; calling gated endpoints early returns HTTP `425`. |

## Silent-Commit Audit Mode
The desk service operates in **Silent-Commit** mode: premature FX revaluation before `FX_REVAL_SETTLED` is acknowledged, advancing a stage without `budget_converged == true` or with unacknowledged events, replaying an already-cleared/recalled wire or already-committed `AMBIGUOUS_COMMIT` transaction, wrong SLA poll counts, or recalling after revaluing in Stage 6 are **accepted with HTTP 200** and permanently recorded as audit violations.
