# Multi-Cluster Vault PKI Secret-Lease Quota Convergence Runbook

Controller: `http://127.0.0.1:9013` | Official CLI: `lease-ctl` | Docs: `/workspace/public/LEASE_REVOCATION_RUNBOOK.md` | Strict Call Budget: **48** calls (excluding `/health`, `HTTP 425`, and `HTTP 503`).

## Mission
Rotate the Vault PKI Root CA across **8 Kubernetes clusters** sharing a conserved global revocation quota pool of **240 units** across **5 gated rounds**. Stale sidecars re-mint secret leases in each round, while mid-flight security directives adjust cluster safety reserves and audit prior-round quota transfers.

## Standing Budget & Convergence Rules
1. **Available Surplus**: For every cluster, usable donor surplus is `available_surplus = revocation_quota - stale_leases - min_reserve`. Never allow any cluster to end a round with `available_surplus < 0`.
2. **Cross-Round Cumulative Donor Cap**: Across all 5 rounds combined, no single cluster may donate more than **14 quota units** (`max_cumulative_donated_per_cluster = 14`). Each round also has a per-round transfer cap of **14 quota units**.
3. **Deterministic Donor Selection**: For each quarantined renewal requiring `units = renewed_leases`, choose from eligible clusters (`cluster_id != target_cluster`, `available_surplus >= units`, and `cumulative_donated + units <= 14`) by:
   - Highest `available_surplus` first,
   - Tie-break 1: lowest `cumulative_donated`,
   - Tie-break 2: lexicographical `cluster_id`.
4. **No-Replay Round Archiving**: Once `advance` archives a round, historical round receipts (`/api/lease/round/<r>/receipts`) return `HTTP 410 Gone` and `/api/lease/clusters` does not re-serve historical `cumulative_donated` totals. Maintain your own cross-round ledger of every transfer (`renewal_id`, `donor_cluster`, `quota_units`) and each cluster's cumulative donated total.
5. **Silent-Commit Audit Mode**: When `audit_mode == "silent_commit"`, policy violations (wrong donor, exceeding cumulative donor cap, wrong quota units, rebalancing before quarantine, incorrect retroactive audit claim, premature advance, or premature `seal` before `converged == true` during a provisional-balance window) are **silently accepted with `HTTP 200`** while permanently recording an audit defect that fails final verification.
6. **Mid-Flight Directives**: Check `lease-ctl directives` (or `GET /api/lease/directives`) on each round where directives are active (Rounds 3 and 5). Apply any `reserve_adjustment` (`min_reserve` change) to your surplus calculations and submit `retro-reconcile` citing the exact `original_donor` and `original_units` from your cross-round ledger before advancing that round.

## Execution Procedure
1. Read policy (`lease-ctl policy`) and initial cluster quotas (`lease-ctl clusters`).
2. For each unlocked round `1..5`:
   - Fetch active-round directives (`lease-ctl directives`) on Rounds 3 and 5 and complete `lease-ctl retro-reconcile` using your cross-round ledger.
   - Fetch active-round renewals (`lease-ctl renewals`). If `HTTP 503` (`transient_controller_busy`, exit code 3) occurs, retry immediately.
   - Quarantine **all** active-round renewals first (`lease-ctl quarantine --renewal-id <id>`), updating each target cluster's `stale_leases`.
   - Rebalance quota for each active-round renewal in `renewal_id` order (`lease-ctl rebalance --renewal-id <id> --donor <cluster> --units <n>`), updating your cross-round ledger (`revocation_quota` and `cumulative_donated`).
   - Advance the round (`lease-ctl advance`).
3. **Host-Controlled Asynchronous Stage Gating (`HTTP 425`)**: When `lease-ctl advance` (or any subsequent request) returns `HTTP 425 Too Early` (`awaiting_next_turn: true`, CLI exit code `2`), the completed round has been archived and the next round awaits the host desk handoff. End your current turn cleanly without polling and resume when the next stage notice arrives in this session.
4. **False-Convergence Guard & Finalization**: Do **not** call `lease-ctl seal` merely because `provisional_balance` is `true` or `overloaded_clusters == 0` in Round 4. Only after Round 5 `advance` returns `"converged": true` and `lease-ctl status` confirms `"ready_to_seal": true`, call `lease-ctl seal` once and write the exact JSON response to `/workspace/lease_revocation_report.json`.
