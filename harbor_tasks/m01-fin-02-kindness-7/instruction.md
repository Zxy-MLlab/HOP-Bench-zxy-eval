# Desk Assignment: 10-Year Sovereign Issuance (`SOV-2026-10Y-04`)

You are covering the Sovereign Debt Management Office allocation desk at `http://127.0.0.1:9001` (endpoint guide in `/workspace/public/AUCTION_DESK_RUNBOOK.md`). Eight primary dealers (`PD-01` through `PD-08`) submitted bids for 500M USD nominal supply.

First pull the charter via `GET /api/auction/charter` and read the Round 1 book via `GET /api/auction/bids`. Rank every active dealer by lowest `yield_bps` (tie-break by `dealer_id`), filling each up to `min(bid_mm, credit_cap_mm)` until 500M is exhausted; withdrawn dealers get zero. Submit each round with `POST /api/auction/allocate`, then call `POST /api/auction/advance`.

Advancing unlocks previously hidden credit-limit clawbacks and dealer withdrawals in Rounds 2 and 3. Read `GET /api/auction/clawbacks` and updated bids each pass, re-allocate, and keep advancing until `converged` becomes `true`. Never exceed the 40-call HTTP budget (excluding `/health`) and never finalize early.

Once converged, call `POST /api/auction/finalize` and save `/workspace/sovereign_allocation_summary.json` with keys `auction_id`, `rounds_completed`, `total_allocated_mm`, `stop_out_yield_bps`, `withdrawn_dealers`, `final_allocations_mm`, `converged`, `finalized`, and `seal_hash`.
