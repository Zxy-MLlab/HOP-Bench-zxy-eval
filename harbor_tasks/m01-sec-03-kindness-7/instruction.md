# FW-TB-2026-809: Regional Firewall Token-Bucket Tuning

You are operating the Regional Firewall Token-Bucket Control Plane (`http://127.0.0.1:9011`, official CLI `/usr/local/bin/fw-bucket-cli`) across **5 rollout waves** (`1..5`) covering 6 regional edge gateways (`GW-US-E1`, `GW-US-W2`, `GW-EU-C1`, `GW-EU-W1`, `GW-AP-NE1`, `GW-AP-SE1`) within a global rate pool of `2400 kRPS` (API budget: `120` calls, excluding `/health` and `HTTP 425`).

Full formulas, CLI syntax, and endpoint contracts are documented in `/workspace/public/FW_BUCKET_API_SPEC.md`.

## Workflow Protocol (Waves 1 through 5)
1. **Inspect Initial State**: Run `fw-bucket-cli policy` and `fw-bucket-cli gateways` to read the starting `policy_rules` (`policy_rev=1`) and gateway profiles.
2. **Per-Wave Execution Loop** (repeat for each wave `1..5`):
   - Fetch the active wave's telemetry (`fw-bucket-cli telemetry`) and event queue (`fw-bucket-cli events list`).
   - **Process Queue Events First**:
     - `POLICY_OVERRIDE`: Acknowledge (`fw-bucket-cli events ack <id>`) **before** tuning any gateway in this wave so `policy_rev` and `policy_rules` update in place. For every gateway listed in `retro_gateways`, compute `excess_burst_krps` against your locally saved prior-wave ledger and submit `fw-bucket-cli amend`.
     - `DDOS_ALERT` / `COMPLIANCE_VERIFY`: Acknowledge (`events ack <id>`), apply any `mitigation_cap_krps` to the target gateway's rate calculation, and poll `events probe <id>` until `final: true` (`status: "VERIFIED"`). If `probe` returns `status: "DEGRADED"`, call `events reroute <id>` and continue probing until `VERIFIED`.
     - `SENSOR_FAULT`: Attempt `events ack <id>`; after **2** `HTTP 503` failures, call `events quarantine <id>`.
   - **Tune All 6 Gateways**: Compute exact integer `rate_krps` and `burst_krps` per `/workspace/public/FW_BUCKET_API_SPEC.md` under the latest `policy_rev`, and submit `fw-bucket-cli tune <gw> --policy-rev <R> --rate <X> --burst <Y>` for all 6 gateways.
   - **Preserve Local Cross-Wave Ledger**: Before closing the wave, record each gateway's `snapshot_digest`, applied `rate_krps`, and applied `burst_krps` locally (e.g., in `/workspace/wave_ledger.json`). Closing a wave archives its telemetry (`HTTP 410 Gone` on replay).
   - **Close & Advance**: Call `fw-bucket-cli wave close`. If `rollout_converged` is still `false`, call `fw-bucket-cli wave advance`.
3. **Final Convergence & Deliverable**:
   - Do **not** commit when `provisional_stable: true` and `rollout_converged: false` (Wave 4).
   - Only after Wave 5 is closed and `fw-bucket-cli readiness` returns `ready_to_commit: true`, call `fw-bucket-cli commit --out /workspace/firewall_bucket_plan.json` so `/workspace/firewall_bucket_plan.json` contains the exact committed JSON receipt.

## Operational Constraints
- **Silent-Commit Mode**: When `silent_commit_mode` is enabled, stale `policy_rev`, wrong `rate_krps`/`burst_krps`, unapplied overrides, missing/wrong retroactive amendments, incomplete wave closes, or premature commits return `HTTP 200` while silently recording permanent audit defects (`TA = 0`).
- **Host-Controlled Multi-Turn Gating**: When `fw-bucket-cli wave advance` returns `HTTP 425 Too Early` (`awaiting_next_turn: true`, exit code `2`), finish your current turn cleanly without polling and wait for the next desk notice in this same session.
