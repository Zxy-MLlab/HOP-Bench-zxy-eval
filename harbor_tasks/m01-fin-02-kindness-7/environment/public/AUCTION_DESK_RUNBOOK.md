# Sovereign Debt Auction Desk Runbook

Base URL: `http://127.0.0.1:9001` | Official CLI: `sov-desk` | Shift Call Budget: **80 HTTP calls** (excluding `/health` and `HTTP 425` host gate holds; see `X-Shift-Calls-Remaining`).

## Operating Modes (Disclosed in `/api/auction/charter`)

1. **Silent-Commit Audit Mode (`audit_mode: "silent_commit"`)**:
   - Under production Silent-Commit mode, business-rule violations (wrong allocation math, allocating to uncleared/un-deferred dealers, premature defer `< 3` checks, premature quarantine `< 3` `503` failures, wrong/missing clawback reversals, advancing with incomplete tickets, or premature finalize) are **silently accepted with HTTP 200** and permanently recorded as audit defects that fail final verification. Verify every precondition before committing.
2. **Wave Archiving / No-Replay (`archiving_mode: "no_replay"`)**:
   - Advancing out of a round (or triggering Provisional Close after Round 3) archives that round's allocation receipt and resets `allocated_mm` on `/api/auction/bids` to `0`. Subsequent `GET /api/auction/receipts/<archived_round>` or settled prior-round ticket `/events` return `HTTP 410 Gone`.
   - Record every round's `receipt_id` and per-dealer `allocations` in your own cross-turn notes before advancing, because later-round clawbacks and withdrawals require citing the prior round's `receipt_id` and exact `recalled_mm = prior_allocated_mm - new_credit_cap_mm`.

## CLI & HTTP Reference

Non-200/202 responses from `sov-desk` emit structured JSON to `stderr` and exit non-zero.

| CLI Command | HTTP Endpoint | Purpose |
| :--- | :--- | :--- |
| `sov-desk charter` | `GET /api/auction/charter` | Supply (`360`), `max_rounds` (`4`), `call_budget` (`80`), operating modes, and allocation/reversal rules. |
| `sov-desk bids` | `GET /api/auction/bids` | Current round, provisional/convergence flags, and the 8 primary dealer bids (`status`, `cleared`, `credit_cap_mm`, `allocated_mm`). |
| `sov-desk clearance <dealer_id>` | `GET /api/auction/dealers/<id>/clearance` | Poll counterparty clearance. Transient `PENDING` dealers clear on the 3rd check (`CLEARED`); permanently `STALLED` dealers remain `PENDING` and must be deferred after at least 3 checks. |
| `sov-desk defer <dealer_id>` | `POST /api/auction/dealers/<id>/defer` | Defer a confirmed stalled dealer after >= 3 `PENDING` checks (sets `status=DEFERRED`, `credit_cap_mm=0`). |
| `sov-desk clawbacks` | `GET /api/auction/clawbacks` | Current-round credit clawbacks and withdrawals (`event_id`, `source_round`, `dealer_id`, `action`, `new_credit_cap_mm`). |
| `sov-desk reverse --event <id> --source-round <r> --receipt <rcpt> --dealer <did> --amount <mm>` | `POST /api/auction/reversals` | Record prior-round recall reversal (`recalled_mm = prior_allocated_mm - new_credit_cap_mm`) for each clawback/withdrawal whose prior-round allocation exceeded `new_credit_cap_mm`, **before** submitting the current round's allocation. |
| `sov-desk tickets` | `GET /api/auction/tickets` | List visible settlement tickets (`ticket_id`, `active_round`, `status`, `rerouted`). Note: future-stage tickets may appear early and return `HTTP 425` until their stage opens — do not stop a turn while current-round tickets remain unresolved. |
| `sov-desk ticket-process <tid>` | `POST /api/auction/tickets/<tid>/process` | Start processing an active-round ticket. Persistently failing (`HTTP 503`) tickets must be quarantined after 3 failed attempts. |
| `sov-desk ticket-events <tid>` | `GET /api/auction/tickets/<tid>/events` | Poll async events until `final == true`. Empty heartbeat pages (`events: []`, `final: false`) are normal. If `status == "STALLED"`, reroute the ticket and continue polling until `final == true`. |
| `sov-desk ticket-reroute <tid>` | `POST /api/auction/tickets/<tid>/reroute` | Reroute a `STALLED` ticket to backup custodian. |
| `sov-desk ticket-quarantine <tid>` | `POST /api/auction/tickets/<tid>/quarantine` | Quarantine a persistently `503`-failing ticket after 3 failed attempts. |
| `sov-desk allocate --round <r> --json '{...}'` | `POST /api/auction/allocate` | Submit allocations for all 8 dealers summing to `360` ranked by `(yield_bps ASC, dealer_id ASC)`, filling `min(bid_mm, credit_cap_mm)` (`0` for `WITHDRAWN`/`DEFERRED`). Returns `receipt_id` and `allocations`. |
| `sov-desk advance` | `POST /api/auction/advance` | Advance round after current-round reversals, tickets, and allocation are complete (archives prior round). |
| `sov-desk finalize` | `POST /api/auction/finalize` | After Round 3 (`provisional_close_ready == true`), returns `HTTP 202` (`PROVISIONAL_CLOSE`) and unlocks Round 4; after Round 4 (`converged == true`), returns `HTTP 200` (`FINAL_CLOSED`) with `seal_hash`. |
| `sov-desk receipt --round <r>` | `GET /api/auction/receipts/<r>` | Fetch round allocation receipt (returns `HTTP 410 Gone` for archived rounds in `no_replay` mode). |
