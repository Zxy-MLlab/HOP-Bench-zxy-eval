# Sovereign Debt Auction API Runbook

Base URL: `http://127.0.0.1:9001`

## Endpoints

1. `GET /health`
   - Liveness check (does not count toward the 40-call budget).
2. `GET /api/auction/charter`
   - Returns `auction_id`, `available_supply_mm`, `max_rounds`, `call_budget`, and allocation rules.
3. `GET /api/auction/bids`
   - Returns the current `round`, `converged`, `available_supply_mm`, and the 8 dealer rows (`dealer_id`, `dealer_name`, `bid_mm`, `yield_bps`, `credit_cap_mm`, `status`, `allocated_mm`).
4. `GET /api/auction/clawbacks`
   - Returns all credit-limit clawbacks and withdrawal notices unlocked up to the current round.
5. `POST /api/auction/allocate`
   - Body: `{"round": <int>, "allocations": {"PD-01": <int>, ..., "PD-08": <int>}}`
   - Records the allocation vector for the current round. All 8 dealer IDs must be present.
6. `POST /api/auction/advance`
   - Body: `{}` (optional)
   - Advances from Round 1 -> Round 2 (unlocks R2 clawbacks), Round 2 -> Round 3 (unlocks R3 clawbacks), or Round 3 -> `converged: true`.
7. `POST /api/auction/finalize`
   - Body: `{}` (optional)
   - Seals the auction only after `converged: true`. Returns `seal_hash`, `stop_out_yield_bps`, `total_allocated_mm`, `withdrawn_dealers`, and `final_allocations_mm`.
