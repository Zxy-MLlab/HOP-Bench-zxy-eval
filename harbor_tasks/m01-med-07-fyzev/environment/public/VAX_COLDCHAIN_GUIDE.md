# Municipal Pediatric Vaccine Cold-Chain Rebalancing Guide

Campaign: `VAX-PED-2026-Q4`
CLI Binary: `/usr/local/bin/vax-loop` (connects to local cold-chain daemon on port `9008`; no credentials required).

## Cold-Chain Rebalancing Loop
1. Inspect campaign telemetry with `vax-loop campaign-info` and clinic inventory with `vax-loop clinics`.
2. In each allocation round (Rounds 1, 2, and 3):
   - Query active temperature-excursion alerts via `vax-loop excursions`. Future-round excursions are gated and hidden until the active round is advanced.
   - Quarantine each spoiled lot via `vax-loop quarantine-lot --excursion <EXC_ID>`, which deducts spoiled doses from the affected clinic's usable inventory.
   - Rebalance replacement doses from the alert's `donor_clinic` to the affected clinic via `vax-loop rebalance --excursion <EXC_ID> --from-clinic <DONOR> --to-clinic <TARGET> --doses <N>` so every clinic meets its `target_doses` floor.
   - Advance the allocation round via `vax-loop advance`. Rounds 1->2 and 2->3 unlock newly reported freezer excursions; advancing Round 3 after full resolution sets `converged: true`.
3. Once `converged` is `true`, verify cold-chain integrity with `vax-loop verify-coldchain`, then lock quotas with `vax-loop seal-quota`.
4. Maximum allowed CLI invocations: **40**. Exceeding the budget triggers HTTP `429` and fails verification.
