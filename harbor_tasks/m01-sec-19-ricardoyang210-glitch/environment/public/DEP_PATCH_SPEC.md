# Dependency Patch-Wave Orchestrator API (`http://127.0.0.1:9015`)

- `GET /health`: Health probe (not billed against budget).
- `GET /api/dep/manifest`: Returns `release_id`, `current_wave`, `max_waves` (3), `total_runner_slots` (80), `call_budget` (40), and `donor_policy`.
- `GET /api/dep/repos`: Lists all 8 microservice repos with `runner_slots`, `required_slots`, and `idle_surplus`.
- `GET /api/dep/regressions`: Lists transitive CVE regressions unlocked for the active wave.
- `POST /api/dep/pin-patch`: Body `{"cve_id": "CVE-W1-01"}`. Pins the patched dependency version and adds `extra_slots` to `required_slots` on `target_repo`.
- `POST /api/dep/reallocate-runners`: Body `{"cve_id": "CVE-W1-01", "from_repo": "SVC-ANALYTICS-ETL", "slots": 3}`. Moves `slots` CI runners from the highest-surplus donor repo (lexicographical tie-break) to `target_repo`.
- `POST /api/dep/advance-wave`: Body `{}`. Unlocks the next wave once all current-wave CVEs are `VERIFIED` and no repo is starved; sets `"converged": true` after Wave 3.
- `GET /api/dep/convergence-gate`: Explicit termination gate returning `converged`, `ready_to_release`, and `starved_repos`.
- `POST /api/dep/release-wave`: Body `{}`. Finalizes the converged release wave and returns `release_digest` plus the canonical deliverable payload.
