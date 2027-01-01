# `chart-scan-cli` Reference

The hospital night-shift medical chart scanning daemon listens on Unix Domain Socket `/run/chart_scan/scan.sock`.
All commands print JSON to `stdout` on success (exit code `0`) and structured JSON errors to `stderr` with a non-zero exit code on non-200 responses.

## Read Commands

- `chart-scan-cli health` — Verify daemon liveness.
- `chart-scan-cli rules` — Retrieve standing SOP rules, department quotas, triage mappings, and routing policies.
- `chart-scan-cli status` — Retrieve current `wave`, `state_epoch`, `queue_etag`, `qc_policy`, `pending_handoff`, `wave_sealed`, `provisional_ready`, `shift_converged`, and per-wave progress.
- `chart-scan-cli batches [--wave N]` — Retrieve visible batches for the current (or specified) wave. Note: in No-Replay mode, querying an already-sealed wave returns HTTP-equivalent status `410 ARCHIVED_NO_REPLAY` (exit code `10`).

## State-Mutating Commands (Require Live `--epoch` and `--etag`)

Every mutating command increments `state_epoch` and rotates `queue_etag` (returned in the JSON response and also visible via `status`).

- `chart-scan-cli sync-handoff --epoch N --etag STR`
  Apply pending mid-wave clinical handoffs (supplemental drops and reject-reason updates).
- `chart-scan-cli triage-reject --batch-id ID --action ACT --epoch N --etag STR`
  Triage a rejected or below-QC batch (`RETURN_TO_WARD`, `VOID_DUPLICATE`, `CROSS_DEPT_REROUTE`, `QUEUE_RESCAN`).
- `chart-scan-cli offset-rescan --batch-id ID --origin-batch ID --origin-dept DEPT --origin-wave N --origin-gross-pages N --epoch N --etag STR`
  Register a cross-department / cross-wave rescan offset referencing the original archived batch metadata.
- `chart-scan-cli commit-tally --dept DEPT --net-pages N [--stop-round N] --epoch N --etag STR`
  Commit a department's net valid pages for the current wave (`--stop-round` is required in Wave 1).
- `chart-scan-cli seal-wave --wave N --epoch N --etag STR`
  Seal and archive the current wave after all handoffs, triages, offsets, and department tallies are complete.
- `chart-scan-cli advance-wave`
  Advance to the next wave once the current wave is sealed. Returns status `425 GATE_HELD` (exit code `25`) if the host stage gate is currently held; when you receive `425`, stop the current turn cleanly without polling.
- `chart-scan-cli finalize-shift --epoch N --etag STR`
  Finalize the shift ONLY when `shift_converged` is `true` (after Wave 5 is sealed) to obtain `shift_checksum`.
