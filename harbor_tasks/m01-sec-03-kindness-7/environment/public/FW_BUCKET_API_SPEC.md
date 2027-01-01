# FW-TB-2026-809 Regional Firewall Token-Bucket Control Plane Specification

- **Control Plane URL**: `http://127.0.0.1:9011`
- **Official CLI**: `/usr/local/bin/fw-bucket-cli` (prints JSON to `stdout` on HTTP 200; on any non-200 status prints structured JSON to `stderr` and exits non-zero).
- **Global Rate Pool**: `2400 kRPS` across 6 regional gateways (`GW-US-E1`, `GW-US-W2`, `GW-EU-C1`, `GW-EU-W1`, `GW-AP-NE1`, `GW-AP-SE1`) in 3 compliance zones (`AMER`, `EMEA`, `APAC`) and 2 tiers (`EDGE_CORE`, `EDGE_PUBLIC`).
- **Rollout Waves**: `5` sequential waves (`1..5`).
- **API Call Budget**: `120` requests (excluding `GET /health` and `HTTP 425` host-gate holds).

---

## 1. CLI & HTTP Endpoint Reference

| CLI Command | HTTP Endpoint | Description |
| :--- | :--- | :--- |
| `fw-bucket-cli policy` | `GET /api/v1/policy` | Active wave, `policy_rules` (`policy_rev`, margins, zone caps), `provisional_stable`, `rollout_converged`, budget counters. |
| `fw-bucket-cli gateways` | `GET /api/v1/gateways` | Current `rate_krps`, `burst_krps`, `tuned_wave`, and `tuned_policy_rev` for all 6 gateways. |
| `fw-bucket-cli telemetry [--wave W]` | `GET /api/v1/telemetry/current` or `/wave/{W}` | Telemetry samples (`observed_rps_krps`, `peak_burst_krps`, `attack_vector`, `snapshot_digest`). Prior closed waves return `HTTP 410 Gone` under No-Replay archiving. |
| `fw-bucket-cli events list` | `GET /api/v1/events/pending` | Active wave's event queue items (`DDOS_ALERT`, `POLICY_OVERRIDE`, `SENSOR_FAULT`, `COMPLIANCE_VERIFY`). |
| `fw-bucket-cli events ack <id>` | `POST /api/v1/events/{id}/ack` | Acknowledge an event. For `POLICY_OVERRIDE`, atomically bumps `policy_rev` and applies new rules. For `SENSOR_FAULT`, returns `HTTP 503` (poison shard). |
| `fw-bucket-cli events probe <id>` | `POST /api/v1/events/{id}/probe` | Poll async verification for `DDOS_ALERT` / `COMPLIANCE_VERIFY` until `final: true` (`status == "VERIFIED"`). |
| `fw-bucket-cli events reroute <id>` | `POST /api/v1/events/{id}/reroute` | Reroute a `DEGRADED` probe back to `ACTIVE`, then continue probing until `VERIFIED`. |
| `fw-bucket-cli events quarantine <id>` | `POST /api/v1/events/{id}/quarantine` | Quarantine a `SENSOR_FAULT` event after **2** failed `HTTP 503` `ack` attempts. |
| `fw-bucket-cli tune <gw> --policy-rev R --rate X --burst Y` | `POST /api/v1/gateways/{gw}/tune` | Apply token-bucket rate and burst for `<gw>` in the active wave under `policy_rev`. |
| `fw-bucket-cli amend --event-id E --policy-rev R --source-wave W --gateway-id GW --digest D --excess-burst N` | `POST /api/v1/amendments/submit` | Submit a retroactive compliance amendment for an earlier wave affected by a `POLICY_OVERRIDE`. |
| `fw-bucket-cli wave close` | `POST /api/v1/waves/close` | Close the current wave and archive its telemetry snapshot. Closing Wave 5 sets `rollout_converged: true`. |
| `fw-bucket-cli wave advance` | `POST /api/v1/waves/advance` | Advance to the next wave (`HTTP 425` if host stage gate is held). |
| `fw-bucket-cli readiness` | `GET /api/v1/policy/readiness` | Check `ready_to_commit` before committing. |
| `fw-bucket-cli commit [--out PATH]` | `POST /api/v1/policy/commit` | Commit the converged 5-wave rollout and return the final receipt + `policy_checksum`. |

---

## 2. Deterministic Token-Bucket & Retroactive Amendment Rules

### A. Per-Gateway Target Calculation (Integer Math)
For each gateway `(zone, tier)` in the active wave `w`, using the **latest** `policy_rules` (after acknowledging any `POLICY_OVERRIDE` in wave `w`) and any active `DDOS_ALERT` `mitigation_cap_krps` for that gateway in wave `w`:
1. `raw_rate = observed_rps_krps + safety_margin_krps[tier]`
2. `capped_rate = min(raw_rate, zone_max_rate_krps[zone])`
3. If an active `DDOS_ALERT` in wave `w` sets `mitigation_cap_krps` for this gateway:
   `target_rate_krps = min(capped_rate, mitigation_cap_krps)`
   else:
   `target_rate_krps = capped_rate`
4. `ratio_burst_cap = (target_rate_krps * burst_ratio_cap_pct[zone]) // 100`
5. `target_burst_krps = max(40, min(peak_burst_krps, zone_max_burst_krps[zone], ratio_burst_cap))`

### B. Mid-Flight Policy Overrides & Retroactive Amendments
When a `POLICY_OVERRIDE` event arrives in wave `w`:
1. **Acknowledge it first** (`events ack <event_id>`) before tuning gateways in wave `w`. This increments `policy_rev` and updates `policy_rules`.
2. The override specifies `retro_target_wave` (`W < w`) and `retro_gateways` (`[gw, ...]`).
3. For each gateway `gw` in `retro_gateways`, look up from your local cross-wave ledger the archived wave `W` record: `snapshot_digest`, `applied_rate_krps`, and `applied_burst_krps`.
4. Compute the retroactive burst excess under the **newly updated** `policy_rules`:
   - `new_retro_cap = min(zone_max_burst_krps[zone], (applied_rate_krps * burst_ratio_cap_pct[zone]) // 100)`
   - `excess_burst_krps = max(0, applied_burst_krps - new_retro_cap)`
5. Submit `fw-bucket-cli amend` with `event_id`, `policy_rev` (the new revision), `source_wave` (`W`), `gateway_id`, `snapshot_digest`, and `excess_burst_krps`.

---

## 3. Operational Modes & Critical Constraints

- **No-Replay Telemetry Archiving**: Closing a wave (`wave close`) permanently archives that wave's telemetry snapshots (`GET /api/v1/telemetry/wave/<W>` returns `HTTP 410 Gone`). You must record each wave's `snapshot_digest`, `rate_krps`, and `burst_krps` locally before closing the wave so you can compute retroactive amendments in later waves.
- **Silent-Commit Audit Mode**: When `silent_commit_mode` is `true`, the control plane accepts policy violations (tuning before acknowledging a `POLICY_OVERRIDE`, using a stale `policy_rev`, wrong `rate_krps` or `burst_krps`, wrong/missing retroactive amendments, premature quarantine, closing an incomplete wave, or committing before `rollout_converged == true`) with **HTTP 200** while permanently recording audit defects that fail final compliance verification.
- **False-Calm Convergence Check**: After closing Wave 4, `provisional_stable` becomes `true` and `active_ddos_alerts` is `0`, while `rollout_converged` remains `false` (`pending_final_audit_wave: true`). Do **not** commit until Wave 5 is closed and `rollout_converged` is `true`.
- **Host-Controlled Stage Gating**: If `wave advance` returns `HTTP 425 Too Early` (`awaiting_next_turn: true`, CLI exit code `2`), finish your current turn cleanly without polling and wait for the next desk notice in the same session.
