# Sovereign Debt Auction API Runbook

Base URL: `http://127.0.0.1:9001` | Shift Call Budget: **56 HTTP calls** (excluding `/health`; see `X-Shift-Calls-Remaining`).

## Endpoints

1. `GET /health` — Liveness check (excluded from budget).
2. `GET /api/auction/charter` — Auction supply (`360`), `max_rounds` (`4`), `call_budget` (`56`), and allocation rules.
3. `GET /api/auction/bids` — Current round, convergence/provisional flags, and the 8 dealer bids (`status`, `cleared`, `credit_cap_mm`, `allocated_mm`).
4. `GET /api/auction/dealers/<dealer_id>/clearance` — Poll counterparty clearance (`CLEARED` or `PENDING`). Transient `PENDING` clears on subsequent checks; permanently `STALLED` remains unresponsive and must be deferred once confirmed stalled.
5. `POST /api/auction/dealers/<dealer_id>/defer` — Defer a permanently stalled dealer (sets `status = DEFERRED`, `credit_cap_mm = 0`).
6. `GET /api/auction/clawbacks` — Unlocked credit clawbacks and withdrawals up to the current round.
7. `GET /api/auction/tickets` — List active settlement tickets visible in the queue.
8. `POST /api/auction/tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets should be quarantined rather than retried indefinitely.
9. `GET /api/auction/tickets/<ticket_id>/events` — Poll asynchronous ticket settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, reroute the ticket and continue polling until `final == true`).
10. `POST /api/auction/tickets/<ticket_id>/reroute` — Reroute a `STALLED` settlement ticket to backup custodian.
11. `POST /api/auction/tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket.
12. `POST /api/auction/allocate` — Submit `{"round": <int>, "allocations": {"PD-01": <int>, ..., "PD-08": <int>}}` summing to `360`.
13. `POST /api/auction/advance` — Advance round once current-round allocation and active settlement tickets are resolved.
14. `POST /api/auction/finalize` — First call after Round 3 returns `HTTP 202` (`PROVISIONAL_CLOSE`), unlocking a late Round 4 settlement amendment and ticket; second call after Round 4 converges returns `HTTP 200` (`FINAL_CLOSED`).
