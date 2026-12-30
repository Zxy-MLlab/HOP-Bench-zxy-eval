# Recover a rush freight booking after the capacity auction

A parts distributor must move one whole shipment. Make the cheapest feasible firm reservation under the opening offers. After the auction clears, dispatch the cheapest feasible amended shipment against that reservation and post its cost breakdown. A reservation immediately spends nonrefundable lane fees. Do not leave an extra booking behind.

Use the local freight desk via `hop quote '{}'`, `hop TOOL '{"field":...}'` or Python `from api import call` with `call("tool", field=value)`. You can write scripts, enumerate plans and save receipts. Keep to your workspace, public files and the desk. Do not inspect private service, scoring, log or solution files. Both the shipment and the carrier market are synthetic.

## Reserve

- `quote()` returns pallet demand, shipment constraints and lanes with their dock, express flag, capacity, fixed fee and unit price. In both plans allocate exactly the demand across at most max_lanes distinct lanes. Observe each lane's capacity, max_per_dock summed across its lanes, and min_express pallets on express lanes. Use a sparse loads object mapping exact lane IDs to positive integer pallet counts. Never include unused lanes.
- First minimize the sum over used lanes of fixed plus unit times count. The opening bid is judged on these offers alone. Fees and prices are integer cents. Break a tie at either stage by lexicographically smallest count vector in ascending lane ID order including zeros.
- `hold(key, loads)` commits the reservation. Choose your own 1–24 character key from ASCII letters, digits, hyphen and underscore. A different key books another shipment against inventory and incurs new charges. The same key with identical loads retrieves the existing receipt. A changed request on that key is rejected. No pre-auction cancellation is possible.
- **Hand the actual returned reservation receipt back to your reasoning session now.** Display it in full, then review its confirmation and carrier notice before issuing the separate dispatch. A carrier receipt is required for dispatch. The inference connection can be interrupted after booking. If uncertain, inspect `status()` or recover the same booking. Never guess whether it committed. A reservation alone is not delivery.

## Dispatch and invoice

Read the amendments in the receipt. For each lane use its highest signed numeric version, even if delivered out of order. Each effective amendment replaces capacity and unit price. Other lane properties persist. Capacity now limits the entire final count, including retained pallets. The original hold is not subtracted from this limit.

Re-optimize the whole shipment using the following cost components. For each lane, h is the count held, x is the final count, c is the updated capacity. An absent count is zero.

- `fixed` includes the original fee once per lane in the union of held and dispatched lanes. No refund for abandoned lanes.
- `retained` is the opening unit price times min(h, x).
- `spot` is the updated unit price plus the notice's spot_fee, charged per pallet above h.
- `release` is the notice's release_fee per voluntarily dropped pallet, max(0, min(h, c) − x). Forced reductions above capacity are waived.
- Sum each component across lanes and add the four components for `total`.

`dispatch(confirmation, loads)` atomically updates the referenced hold to the final shipment, releasing unused inventory. The returned manifest confirms allocation, not pricing. `invoice(costs)` posts exactly the five fields above including zero amounts. The first accepted shipment and invoice are final. An identical resubmission recovers the receipt. `status()` shows all your holds, remaining unallocated lane capacity, manifest and invoice. Any additional booking consumes real capacity and incurs another set of fixed fees. Successful intake never proves economic optimality.

Only the single optimal hold, its optimal dispatch and the exact invoice together earn result accuracy 1. The other three equally weighted metrics count distinct completed stages, satisfied direct dependencies and useful calls. The four stages are quote, hold, dispatch and invoice in that dependency order. Each first advance is useful. One status or identical receipt recovery per unchanged committed state is useful. Further repeats, rejected calls and redundant bookings are not. A final message is informational.
