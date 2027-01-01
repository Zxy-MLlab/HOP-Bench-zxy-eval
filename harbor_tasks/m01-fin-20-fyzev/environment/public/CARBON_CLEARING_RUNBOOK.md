# Carbon Vintage Clearing Registry CLI Runbook (`carbon-cli`)

All clearing operations communicate with the root-owned registry daemon over Unix Domain Socket `/run/carbon-clearing/registry.sock` via the official CLI `/usr/local/bin/carbon-cli`.

## Exit Codes & Structured Error Output
- On `status == 200`, `carbon-cli` prints JSON to `stdout` and exits `0`.
- On any non-200 response (`202`, `409`, `410`, `422`, `425`, `503`), `carbon-cli` prints structured JSON `{"status": <code>, "code": "<REASON>", "data": {...}}` to `stderr` and exits with a non-zero exit code (`22` for 202, `25` for 425, `53` for 503, `10` for 410).

## Subcommands
- `carbon-cli charter` — Inspect standing valuation, SLA attestation, retroactive adjustment, and finalization rules.
- `carbon-cli status` — View `current_wave`, `submitted_waves`, `archived_waves`, `book_balanced`, `provisional_ready`, `final_reopen_check_pending`, `converged`, and `finalized`.
- `carbon-cli wave-data [--wave N]` — Retrieve the vintage lot register (Wave 1) and active rule directives for Wave `N`. Under No-Replay mode, requesting an archived wave returns `410 WAVE_ARCHIVED_NO_REPLAY`.
- `carbon-cli attest --lot LOT-XX` — Run SLA-tiered attestation:
  - `202 PENDING_ATTEST`: slow channel; keep polling until `200 ATTESTED`.
  - `503 ATTEST_UNAVAILABLE`: stop at **exactly 2** attempts for `EXPEDITED` and **exactly 3** attempts for `STANDARD`, then place the lot in `audit_hold`.
- `carbon-cli adjust --target-wave W --receipt REC --lot LOT-XX --delta N --reason CODE` — Submit a retroactive recalculation adjustment referencing the exact `receipt_id` returned when `target-wave` was submitted. Must be executed **before** `submit-wave` for the current wave.
- `carbon-cli submit-wave --wave N --file <path.json>` — Submit `{"active_lots": {...}, "registry_totals": {...}}` for Wave `N` and capture the returned `receipt_id` in your cross-turn ledger.
- `carbon-cli advance` — Archive the current wave and advance to the next wave (or mark `converged: true` after Wave 5). If the host gate is holding the next stage, `advance` persists stage readiness and exits `25` with `425 STAGE_GATE_HELD`.
- `carbon-cli finalize` — Seal final clearing and obtain `registry_seal`. Only valid when `converged == true` and `final_reopen_check_pending == false`.
