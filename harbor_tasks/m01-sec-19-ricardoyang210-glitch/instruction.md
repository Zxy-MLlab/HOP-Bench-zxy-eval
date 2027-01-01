---
rfc: SEC-REL-2026-19
cli: /usr/local/bin/dep-wave
socket: /run/dep_patch/orchestrator.sock
scope: 8 microservice repositories, 4 gated CI patch waves
budget_limit: 75 RPC calls (excluding health, 425 gate probes, and retryable transient_busy 503)
artifact: /workspace/dep_patch_convergence.json
---

## Supply-Chain Dependency Patch-Wave Specification

An upstream OpenSSL/gRPC/TLS transitive vulnerability cascade affects our microservice fleet. The local release orchestrator (`dep-wave`, backed by `/run/dep_patch/orchestrator.sock`) tracks **80 shared CI runner slots** across **8 microservice repositories** over **4 gated build waves**.

Full CLI contract details live in `/workspace/public/DEP_PATCH_SPEC.md`.

### Wave Progression, Recall & Allocation Invariants

| Invariant | Requirement |
| --- | --- |
| Initialization | Run `dep-wave manifest` and `dep-wave repos` before mutating any repository. |
| Wave Locking & No-Replay Archiving | Wave `k+1` advisories remain hidden until Wave `k` advances. Under **No-Replay Archiving** (`audit_mode: silent_commit`), advancing from Wave `k` permanently archives Wave `k` advisory and reallocation details (`status: 410`). **Maintain your own cross-wave ledger** of every pinned `cve_id`, `patched_pkg`, `extra_slots`, and donor `from_repo` before advancing. |
| Two-Phase Mutation | Within each wave that has active regressions, run `dep-wave regressions`, pin **all** active advisories via `dep-wave pin`, then reallocate CI runners in **ascending `cve_id` order** via `dep-wave reallocate`. |
| Live Donor Policy | Before reallocating in a wave, inspect live `dep-wave repos` for `donor_frozen`. Select the eligible donor repository (`repo_id != target_repo`, `donor_frozen == false`, `idle_surplus >= slots`) with **maximum `idle_surplus`**; break ties by **alphabetically smallest `repo_id`**. |
| Upstream Patch Recalls | Whenever `manifest` shows `pending_recalls > 0`, run `dep-wave recalls` and roll back each recalled prior-wave patch via `dep-wave rollback --cve <id> --pkg <original_patched_pkg> --release-slots <original_extra_slots> --return-to <original_donor_repo>` using your cross-wave ledger before advancing. |
| Provisional Green (False Calm) Rule | A mid-cycle wave may report `regressions: []`, `starved_repos: 0`, and `"provisional_green": true` while `"converged": false`. **`provisional_green` is NOT final convergence.** Do **not** call `dep-wave release` until `"converged": true` AND `dep-wave gate` confirms `"ready_to_release": true`. |
| Async Attestation Queue | Before calling `dep-wave advance` in any wave, inspect `dep-wave attest-list` and complete every ticket with `active_wave <= current_wave`: start via `attest-process`, poll `attest-events` past empty heartbeat pages until `final == true` (calling `attest-reroute` if `status == "STALLED"`), and quarantine any persistently `503`-failing ticket via `attest-quarantine` after **exactly** `sla_retries` failed `attest-process` attempts (no fewer, no more). |
| Silent-Commit Audit Mode | Under `audit_mode: silent_commit`, the orchestrator does **not** reject policy errors with HTTP 409/400 guardrails: premature `release` during `provisional_green`, selecting a wrong/frozen donor, wrong slot counts, wrong rollback ledger metadata, advancing an incomplete wave, or quarantining with an imprecise retry count are **silently accepted with status 200** while permanently recording an audit violation (invalidating final release accuracy). |
| Termination Gate | Loop `dep-wave advance` until `"converged": true`. Then run `dep-wave gate` (confirming `"ready_to_release": true`) before calling `dep-wave release`. |
| Call Cap | Stay at or below **75** billed RPC calls; avoid redundant probes. |

### Required Deliverable Schema (`/workspace/dep_patch_convergence.json`)
Write the exact JSON payload returned by `dep-wave release` to `/workspace/dep_patch_convergence.json`:
`release_id`, `waves_completed`, `total_runner_slots`, `rollbacks_executed`, `reallocations_executed`, `attestation_summary`, `final_repos`, `converged`, and `release_digest`.

## Multi-Turn Asynchronous Stage Gating & Transient Congestion
- Under host-controlled asynchronous stage gating, accessing a newly unlocked wave before the host releases the next desk handoff returns `status: 425` (`awaiting_next_turn: true`, CLI exit code `2`). **Only** when you receive `status: 425` / `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all waves until convergence and finalization.
- Transient backend congestion on `dep-wave advance` may return `status: 503` (`"error": "transient_busy", "retryable": true`, CLI exit code `3`); immediately retry `dep-wave advance` rather than terminating the turn early.
