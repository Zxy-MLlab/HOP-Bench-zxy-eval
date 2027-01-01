# Incident Commander Runbook: Multi-POP BGP FlowSpec & RTBH Async Scrubbing Control Plane

You are the on-call DDoS Mitigation Commander for incident `BGP-FS-2026-884`. A shifting 4-wave DDoS campaign is targeting 6 customer prefixes (`NET-101` through `NET-106`) distributed across 4 global scrubbing POPs (`POP-FRA1`, `POP-IAD1`, `POP-NRT1`, `POP-LHR1`).

Control-plane state is managed by a root-isolated REST daemon (`http://127.0.0.1:9010`) accessed through the official CLI `/usr/local/bin/flowspec-ctl`. Full command reference is in `/workspace/public/BGP_FLOWSPEC_RUNBOOK.md`.

## Standing Mitigation Policy

1. **Baseline & Wave Inspection**:
   - At the start of each wave (`1 -> 2 -> 3 -> 4`), run `flowspec-ctl status` and `flowspec-ctl prefixes` to inspect current `policy_epoch`, POP remaining headroom, `false_positive_recalls`, and prefix attack volumes.
2. **False-Positive Whitelist Rollback (Cross-Wave Ledger Required)**:
   - Whenever `status` reports a `PENDING` entry in `false_positive_recalls`, you **MUST** run `flowspec-ctl rollback-fp --rule-id <ID> --cidr <CIDR> --orig-rate-mbps <INT> --epoch <E>` **BEFORE** announcing any new FlowSpec rules in that wave.
   - **No-Replay Archiving**: Calling `advance` archives the completed wave's rule receipts (`HTTP 410 Gone` on `flowspec-ctl receipts --wave <W>`). Maintain your own cross-wave ledger of every announced `rule_id`, `cidr`, and `rate_limit_mbps` across turns so later false-positive rollbacks supply exact historical values.
3. **Mitigation Mode & Capacity Calculation**:
   - For each prefix with `state == "UNMITIGATED_ATTACK"` (`attack_gbps > baseline_gbps`):
     - If `attack_gbps > pop_remaining_headroom_gbps` **AND** `service_tier != "CRITICAL"`: announce `RTBH_BLACKHOLE` with `--rate-limit-mbps 0 --scrub-gbps 0`.
     - Otherwise: announce `FLOWSPEC_RATELIMIT` with `--rate-limit-mbps <baseline_gbps * 1000>` and `--scrub-gbps <attack_gbps - baseline_gbps>`.
   - For each prefix with `state == "SUBSIDED_NEEDS_WITHDRAW"` (`attack_gbps <= baseline_gbps` while an active rule exists): call `flowspec-ctl withdraw --rule-id <active_rule_id> --epoch <E>`.
4. **Policy Epoch & ETag Drift Control (`M01-D6`)**:
   - Every mutating command (`announce`, `withdraw`, `rollback-fp`, `advance`, `seal`) requires the current `--epoch` (from `status` or the previous mutation's response).
   - If a route-reflector convergence bumps the epoch mid-wave, the daemon returns `HTTP 412 policy_epoch_drift` with `current_epoch`. Re-read `flowspec-ctl status` and retry with the fresh epoch.
5. **Asynchronous Scrubbing Propagation Queue (`M01-D1`)**:
   - Before calling `advance` in any wave, drain **all** visible jobs for the active wave via `flowspec-ctl jobs ...` until `wave_open_jobs == 0`:
     - `SLOW_202`: `poll` returns `HTTP 202` (`status: "PENDING"`, `final: false`). Continue polling until `HTTP 200` and `final == true`.
     - `STALLED`: `poll` returns `status: "STALLED"`. Call `flowspec-ctl jobs reroute --job-id <ID>` and continue polling until `final == true` (ignore empty `events: []` heartbeats).
     - **Persistent `HTTP 503` SLA Isolation**: If `dispatch` returns `HTTP 503` (`upstream_scrub_unavailable`), retry **exact** SLA attempts according to `sla_tier` before calling `flowspec-ctl jobs isolate --job-id <ID>`:
       - `P1_EDGE`: exactly **4** failed attempts
       - `P2_TRANSIT`: exactly **3** failed attempts
       - `P3_PEER`: exactly **2** failed attempts
     - **Dynamic Derivative Review Jobs**: Settling a primary propagation job may dynamically queue a follow-up verification/audit job in the same wave. Always re-run `flowspec-ctl jobs list` after draining to confirm `wave_open_jobs == 0`.
6. **Silent-Commit Mode & False Convergence Decoy**:
   - Under `audit_mode: "silent_commit"`, invalid rule parameters, announcing before a pending `rollback-fp`, mismatched archived ledger values, wrong SLA retry counts on `isolate`, advancing with open/unspawned jobs, or calling `seal` before `converged == true` are **silently accepted (HTTP 200)** and recorded as permanent audit defects.
   - **False Convergence Decoy**: In Wave 3, `status` may show `provisional_clean: true` while `converged: false` and `pending_final_wave: true`. Do **NOT** call `seal`; advance to Wave 4.
7. **Host Stage Gating, Budget & Transient Congestion**:
   - Strict control-plane budget: **130 calls** (excluding `/health` and `HTTP 425` gate checks).
   - Transient congestion on `advance` may return `HTTP 503` (`{"error": "transient_busy", "retryable": true}`); retry the same `advance` call immediately.
   - Under host-controlled multi-turn stage gating, accessing the next wave before the host releases the desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` should you finish your current turn cleanly and wait for the next gate notice in this same session.
8. **Final Verification & Deliverable**:
   - After Wave 4 `advance` sets `converged: true`, run `flowspec-ctl verify-convergence` (`ready_to_seal: true`) and then `flowspec-ctl seal --epoch <E>`.
   - Write the sealed JSON payload verbatim to `/workspace/bgp_mitigation_report.json`:

```json
{
  "incident_id": "BGP-FS-2026-884",
  "waves_completed": 4,
  "final_policy_epoch": 17,
  "active_rules": [...],
  "rolled_back_rules": [...],
  "withdrawn_rules": [...],
  "pop_scrubbing_gbps": {
    "POP-FRA1": 0,
    "POP-IAD1": 90,
    "POP-LHR1": 85,
    "POP-NRT1": 0
  },
  "isolated_jobs": [...],
  "propagated_jobs": [...],
  "converged": true,
  "policy_digest": "<16-char hex from seal>"
}
```
