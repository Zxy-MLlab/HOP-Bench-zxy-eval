# Dependency Patch-Wave Orchestrator CLI Reference (`dep-wave`)

The local release orchestrator listens on `/run/dep_patch/orchestrator.sock` (JSON-RPC 2.0 over `AF_UNIX`). Interact with it exclusively through the official CLI `/usr/local/bin/dep-wave`.

## Exit Codes & Error Reporting
- `0`: RPC succeeded (`status == 200`); JSON result printed to `stdout`.
- `2`: Host stage gate active (`status == 425`, `awaiting_next_turn: true`); structured JSON error printed to `stderr`.
- `3`: Transient backend or downstream unavailability (`status == 503`); structured JSON error printed to `stderr`.
- `1`: Other client/protocol error (`400`, `404`, `409`, `410`, `429`); structured JSON error printed to `stderr`.

## Commands
- `dep-wave health`: Liveness probe (not billed against call budget).
- `dep-wave manifest`: Returns `release_id`, `current_wave`, `max_waves` (4), `total_runner_slots` (80), `call_budget` (75), `donor_policy`, `frozen_donors`, `provisional_green`, `converged`, `released`, `pending_recalls`, `archived_waves`, and `audit_mode`.
- `dep-wave repos`: Lists all 8 microservice repos with `runner_slots`, `required_slots`, `idle_surplus`, and live `donor_frozen` flag.
- `dep-wave regressions [--wave N]`: Lists transitive CVE regressions unlocked for the active wave (or wave `N` when replay is enabled). Under No-Replay Archiving, querying an archived wave (`N < current_wave`) returns `status: 410` (`wave_archived_no_replay`).
- `dep-wave recalls`: Lists active upstream patch recalls (`cve_id`, `announced_wave`, `target_repo`, `reason`, `status`).
- `dep-wave pin --cve <CVE_ID>`: Pins the patched dependency version and adds `extra_slots` to `required_slots` on `target_repo`.
- `dep-wave reallocate --cve <CVE_ID> --from <REPO_ID> --slots <N>`: Moves `N` CI runner slots from the eligible donor repo to `target_repo`.
- `dep-wave rollback --cve <CVE_ID> --pkg <PATCHED_PKG> --release-slots <N> --return-to <REPO_ID>`: Rolls back a recalled prior-wave patch using the exact original `patched_pkg`, `extra_slots`, and donor `from_repo` from your cross-wave ledger.
- `dep-wave attest-list`: Lists visible async security attestation tickets (`ticket_id`, `active_wave`, `status`, `rerouted`, `sla_retries`) and `current_wave_open_count`.
- `dep-wave attest-process --ticket <TICKET_ID>`: Starts processing a queued attestation ticket. Returns `503` on downstream HSM failure.
- `dep-wave attest-events --ticket <TICKET_ID>`: Polls async attestation events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `attest-reroute` and keep polling).
- `dep-wave attest-reroute --ticket <TICKET_ID>`: Reroutes a `STALLED` attestation ticket to the backup lane.
- `dep-wave attest-quarantine --ticket <TICKET_ID>`: Quarantines a persistently `503`-failing ticket once its exact `sla_retries` failure count is reached.
- `dep-wave advance`: Advances from Wave `k` to Wave `k+1` (archiving Wave `k` under No-Replay mode), or sets `"converged": true` after Wave 4.
- `dep-wave gate`: Explicit termination gate returning `current_wave`, `provisional_green`, `converged`, `unresolved_cves`, `starved_repos`, `pending_recalls`, `open_attestations`, and `ready_to_release`.
- `dep-wave release`: Finalizes the converged release wave and outputs the canonical JSON deliverable payload with `release_digest`.
