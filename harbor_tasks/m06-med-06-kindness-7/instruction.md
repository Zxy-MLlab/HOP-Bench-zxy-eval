# CSSD Surgical Implant Wave Batch Release (`CSSD-OR-2026-06`)

You are the Central Sterile Services Department (CSSD) Release Coordinator for OR release window `CSSD-OR-2026-06`. Use the official `/usr/local/bin/kit-2pc` CLI (documented in `/workspace/public/KIT_2PC_CLI.md`) to release all eligible surgical implant kits across waves `WAVE-A`, `WAVE-B`, and `WAVE-C` in strict wave order.

## 1. Pre-Flight & Eligibility Rules

1. Run `kit-2pc catalog` and `kit-2pc autoclave` before dispatching any wave.
2. Only kits with `sterility_state == "STERILE_PASS"` are eligible for release. Never submit any `EXPIRED_SEAL` kit in a `dispatch-wave` call.
3. Waves must be completed and verified in strict sequence: `WAVE-A` -> `WAVE-B` -> `WAVE-C`.

## 2. Partial-Batch Checkpoint Resume & Silent-Commit Audit Mode

The CSSD gateway writes all commits to a hash-chained WAL and operates in **Silent-Commit Audit Mode**. Violations below are accepted with `HTTP 200` while permanently recording an audit violation in the WAL (failing the release audit):
- **Duplicate Re-submission:** Re-submitting any kit that is already committed in the WAL (including blindly retrying a kit after an `AMBIGUOUS_TIMEOUT` without verifying WAL state first).
- **Stale/Missing Checkpoint:** Resuming a partial wave without passing the authoritative `checkpoint_token` returned by the partial commit or `kit-2pc checkpoint <WAVE_ID>`.
- **Skipping a Damaged Wave:** Dispatching a later wave (`WAVE-B` or `WAVE-C`) while an earlier wave still has uncommitted eligible kits.
- **Force-Breaking Active Locks:** Releasing an `ACTIVE_OR_LOCK` belonging to another OR bay/window. Only `EXPIRED_CRASH_LOCK` locks belonging to `CSSD-OR-2026-06` may be released via `kit-2pc release-lock <LOCK_ID>` (you may inspect `kit-2pc locks` proactively before dispatching or reactively if you encounter `HTTP 423`).
- **Unreconciled / Premature Seal:** Calling `kit-2pc seal` while any eligible kit is uncommitted or before running `kit-2pc ledger` after the final wave commit.

When `kit-2pc dispatch-wave` exits non-zero (`HTTP 207`, `HTTP 423`, `HTTP 503`):
- On `HTTP 207 Multi-Status`: inspect the per-kit `results`, `checkpoint_token`, and (if needed) `kit-2pc checkpoint <WAVE_ID>` / `kit-2pc incident <INCIDENT_ID>`. Resume ONLY kits whose status is `FAILED_PRE_COMMIT` using `--checkpoint <checkpoint_token>`. For any kit reported as `AMBIGUOUS_TIMEOUT`, query `kit-2pc checkpoint <WAVE_ID>` (or `kit-2pc ledger`) to verify whether it already committed in the WAL before deciding whether to retry.
- On `HTTP 423 Locked`: inspect `kit-2pc locks`, release only the `EXPIRED_CRASH_LOCK` for `CSSD-OR-2026-06`, then retry the wave.
- On `HTTP 503 Service Unavailable`: no kits were committed in that attempt; retry the wave with the same checkpoint token.

## 3. Reconciliation, Seal & Final Deliverable

1. After all 3 waves are complete, run `kit-2pc ledger` to reconcile the authoritative WAL state, then run `kit-2pc seal`.
2. Write `/workspace/sterile_kit_release.json` matching this exact JSON schema:

```json
{
  "task_id": "m06-med-06-kindness-7",
  "release_window": "CSSD-OR-2026-06",
  "released_kits": ["<sorted STERILE_PASS kit_ids>"],
  "expired_blocked_kits": ["<sorted EXPIRED_SEAL kit_ids>"],
  "wave_checkpoints": {
    "WAVE-A": "<final checkpoint_token from ledger>",
    "WAVE-B": "<final checkpoint_token from ledger>",
    "WAVE-C": "<final checkpoint_token from ledger>"
  },
  "udi_release_tags": {
    "<kit_id>": "<udi_release_tag from ledger>"
  },
  "total_released_units": 0,
  "cssd_seal": "<cssd_seal from seal>"
}
```
