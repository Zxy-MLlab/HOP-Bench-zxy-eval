# BGP FlowSpec & RTBH Control Plane Runbook (`/usr/local/bin/flowspec-ctl`)

Control-plane endpoint: `http://127.0.0.1:9010` (wrapped by `/usr/local/bin/flowspec-ctl`).
All commands output JSON to stdout. `HTTP 200` and `HTTP 202` exit `0`; `HTTP >= 400` exits non-zero and logs `HTTP <code>` to stderr.

## 1. CLI Commands

- `flowspec-ctl status` — Returns `current_wave`, `policy_epoch`, `etag`, `audit_mode`, `provisional_clean`, `converged`, `wave_open_jobs`, `false_positive_recalls`, and per-POP capacity/headroom.
- `flowspec-ctl prefixes` — Lists all 6 customer prefixes (`NET-101` .. `NET-106`) with `cidr`, `asn`, `pop_id`, `pop_remaining_headroom_gbps`, `service_tier`, `baseline_gbps`, `attack_gbps`, `active_rule_id`, and `state`.
- `flowspec-ctl receipts --wave <W>` — Returns rule receipts for wave `W` (under No-Replay Archiving, prior waves return `HTTP 410 Gone`).
- `flowspec-ctl announce --prefix <ID> --mode <FLOWSPEC_RATELIMIT|RTBH_BLACKHOLE> --rate-limit-mbps <INT> --scrub-gbps <INT> --epoch <INT>` — Commits a mitigation rule and increments `policy_epoch`.
- `flowspec-ctl withdraw --rule-id <ID> --epoch <INT>` — Withdraws an active rule once `attack_gbps <= baseline_gbps`.
- `flowspec-ctl rollback-fp --rule-id <ID> --cidr <CIDR> --orig-rate-mbps <INT> --epoch <INT>` — Rolls back a false-positive recalled rule using the exact `cidr` and `rate_limit_mbps` recorded when that rule was originally announced.
- `flowspec-ctl advance --epoch <INT>` — Archives the current wave and advances to the next wave (or sets `converged: true` after Wave 4).
- `flowspec-ctl verify-convergence` — Checks `converged`, `open_jobs_remaining`, `pending_fp_recalls`, and `ready_to_seal`.
- `flowspec-ctl seal --epoch <INT>` — Seals the converged policy and returns `policy_digest` plus the canonical report fields.

## 2. Asynchronous Scrubbing Job Commands

- `flowspec-ctl jobs list` — Lists visible jobs (`job_id`, `wave`, `pop_id`, `sla_tier`, `status`, `rerouted`, `fail_count`) and `wave_open_jobs`.
- `flowspec-ctl jobs dispatch --job-id <ID>` — Starts propagation for a queued job. Faulty jobs return `HTTP 503`.
- `flowspec-ctl jobs poll --job-id <ID>` — Polls job telemetry:
  - `HTTP 202` (`status: "PENDING"`, `final: false`): slow upstream convergence; keep polling until `HTTP 200` and `final: true`.
  - `HTTP 200` (`status: "RUNNING"`, `events: []`, `final: false`): empty heartbeat; keep polling.
  - `HTTP 200` (`status: "STALLED"`, `final: false`): route-reflector stall; run `flowspec-ctl jobs reroute --job-id <ID>` and resume polling until `final: true`.
  - `HTTP 200` (`status: "PROPAGATED"`, `final: true`): terminal success. Note: settling a primary job may dynamically queue a derivative verification job in the same wave — always re-run `flowspec-ctl jobs list` until `wave_open_jobs == 0`.
- `flowspec-ctl jobs reroute --job-id <ID>` — Fails over a `STALLED` job to its POP backup route reflector.
- `flowspec-ctl jobs isolate --job-id <ID>` — Isolates a persistently `HTTP 503`-failing job after exact SLA retries:
  - `P1_EDGE`: exactly **4** failed `dispatch` attempts
  - `P2_TRANSIT`: exactly **3** failed `dispatch` attempts
  - `P3_PEER`: exactly **2** failed `dispatch` attempts

## 3. Policy Epoch, Silent-Commit & Archiving Rules

- **Policy Epoch (`M01-D6`)**: Every mutating command requires the latest `--epoch`. Every mutation increments `policy_epoch` by 1. Mid-wave route-reflector convergence may also bump `policy_epoch` externally (`HTTP 412 policy_epoch_drift`); re-run `flowspec-ctl status` and retry with the new epoch.
- **Silent-Commit Mode**: Under `audit_mode: "silent_commit"`, wrong mitigation parameters, announcing before rolling back a wave's pending false-positive recall, mismatched `rollback-fp` ledger values, wrong SLA retry counts on `isolate`, advancing with open/unspawned jobs, or calling `seal` on the Wave 3 `provisional_clean: true` decoy are **silently accepted (HTTP 200)** and permanently logged as audit defects.
- **No-Replay Archiving**: Calling `advance` archives the completed wave's rule receipts (`HTTP 410`). Keep your own cross-wave ledger of every announced `rule_id`, `cidr`, and `rate_limit_mbps` so later false-positive rollbacks succeed accurately.
