# `fx-pool` CLI Gateway Reference

The FX Liquidity Pool daemon exposes a Unix-domain JSON-RPC 2.0 service accessed exclusively through the `/usr/local/bin/fx-pool` CLI. Every invocation prints a JSON object `{"status": <int>, "code": <str>, "result": <object>}` and exits with a deterministic exit code:

| Status | Exit Code | Meaning |
| --- | :---: | --- |
| `200` | `0` | Success |
| `202` | `22` | Async state (`PROCESSING` or `AMBIGUOUS_SETTLEMENT`) |
| `423` | `23` | Branch blocked (`BRANCH_BLOCKED` or `BRANCH_PREREQ_UNMET`) |
| `425` | `25` | Next settlement window gate held (`GATE_LOCKED`) |
| `503` | `53` | Transient correspondent/engine unavailability (`CORR_UNAVAILABLE` or `WINDOW_SETTLEMENT_BUSY`) |
| Other | `1` | Validation or lookup error |

## Commands

- `fx-pool health` — Verify daemon liveness.
- `fx-pool rules` — Return authoritative pool policy, FX conversion formula, reroute prerequisites, and confirmation SLA thresholds.
- `fx-pool state` — Return current window (`1..5`), global pool cap, `provisional_balanced`, `converged`, `open_confirmations`, `pending_reversals`, and all 4 correspondent branches (`status`, `fx_num`, `fx_den`, `credit_limit_usd`, `funded_usd`, `cumulative_local`, `target_usd`, `effective_target_usd`, `has_window_feed`, `reconciled_this_window`).
- `fx-pool branch-feed --branch <BRANCH> [--cursor <N>]` — Fetch paginated clearing entries for a branch in the current window. Keep advancing `--cursor` until `has_more == false` and `pending_items == 0` (ignore empty heartbeat pages and `window_provisional_closed` decoys while `has_more == true`).
- `fx-pool branch-reroute --branch <BRANCH> --backup-correspondent <CORR>` — Reroute a `BLOCKED_NOSTRO` branch to its designated `backup_correspondent` once prerequisite open branches have been progressed.
- `fx-pool branch-reconcile --branch <BRANCH> --count <N> --net-local <SUM>` — Commit the reconciled entry count and summed `delta_local` for the branch in the current window.
- `fx-pool transfer-recall --branch <BRANCH> --usd-amount <USD>` — Recall excess USD liquidity from a branch whose `funded_usd` exceeds its tightened `credit_limit_usd`.
- `fx-pool transfer-reverse --transfer-id <TX_ID> --usd-amount <USD>` — Reverse a recalled prior-window transfer using the exact historical USD amount recorded in your own cross-window ledger.
- `fx-pool transfer-allocate --branch <BRANCH> --usd-amount <USD>` — Allocate USD liquidity to an open/rerouted branch up to `effective_target_usd`. Record every returned `transfer_id` and `usd_amount` in your own ledger before advancing windows.
- `fx-pool confirm-list` — List settlement confirmations and `open_confirmations` count.
- `fx-pool confirm-settle --confirm-id <ID>` — Attempt to settle an open confirmation.
- `fx-pool confirm-tx-status --confirm-id <ID>` — Query whether an `AMBIGUOUS_SETTLEMENT` confirmation was already committed (`committed: true/false`).
- `fx-pool confirm-quarantine --confirm-id <ID>` — Quarantine a permanently failing (`503 CORR_UNAVAILABLE`) confirmation after its exact SLA retry count.
- `fx-pool window-advance` — Snapshot the current window and advance to the next window (or mark `converged: true` after Window 5).
- `fx-pool pool-seal` — Seal the converged liquidity pool and obtain `seal_receipt`.
