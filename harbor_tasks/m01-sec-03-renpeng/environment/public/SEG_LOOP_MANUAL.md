# `seg-loop` Operator Manual

`/usr/local/bin/seg-loop` communicates with the root-owned micro-segmentation daemon on `127.0.0.1:9012`.

## Subcommands
- `seg-loop posture` — Rollout ID, active wave (`1..3`), `max_slots` (`4`), `free_slots`, `calls_used`/`40`, `converged`, `certified`.
- `seg-loop zones` — List all 8 workload zones (`zone_id`, `name`, `state`, `scrub_status`).
- `seg-loop dependencies` — Reveal lateral-movement exposure and required `release` / `quarantine` actions for the current wave only.
- `seg-loop release --zone <ZONE-ID>` — Transition a `CLEARED` quarantined zone to `ISOLATED_CLEAN`, freeing 1 quarantine slot.
- `seg-loop quarantine --zone <ZONE-ID>` — Consume 1 free slot to move an `EXPOSED` zone into `QUARANTINED`.
- `seg-loop advance` — Verify current wave completion and reveal the next wave's lateral-movement graph (or set `converged: true` after Wave 3).
- `seg-loop audit-ready` — Verify zero exposed zones and `ready_to_certify: true`.
- `seg-loop certify` — Certify the converged micro-segmentation rollout and return `rollout_digest` and the full ledger object.
