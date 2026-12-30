# `rev-draw` CLI Reference

`rev-draw` is installed at `/usr/local/bin/rev-draw` and communicates with the local syndicate drawdown daemon (`http://127.0.0.1:9004`). Every invocation counts toward the 24-call budget.

| Command | Description |
|---|---|
| `rev-draw facility` | Return facility metadata (`facility_id`, `target_drawdown_usd`, `current_round`, `converged`, `calls_used`, `call_budget`). |
| `rev-draw lenders` | List all 8 syndicate lenders with `currency`, `drawn_usd`, `max_capacity_usd`, and `headroom_usd`. |
| `rev-draw events` | List active-round FX haircut clawbacks and the designated reallocation targets for the current round. |
| `rev-draw clawback --lender <ID>` | Apply the pending FX haircut clawback for `<ID>` in the current round. |
| `rev-draw reallocate --lender <ID> --amount <USD>` | Reallocate `<USD>` (integer) of unfunded shortfall to `<ID>` without exceeding `max_capacity_usd`. |
| `rev-draw advance` | Close the current round (requires 0 pending clawbacks and 0 shortfall) and unlock the next round or mark `converged: true`. |
| `rev-draw verify` | Verify convergence state, zero shortfall, and call-budget compliance. |
| `rev-draw finalize` | Seal the converged drawdown facility and return `seal_digest` and final totals. |
