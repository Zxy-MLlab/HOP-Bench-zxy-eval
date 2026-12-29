# Zero-Trust Micro-Segmentation Quarantine Rollout (`ZT-SEG-2026-615`)

> **OPERATIONAL NOTICE:** Eight internal workload zones (`ZONE-01` .. `ZONE-08`) share **4** inline quarantine inspection slots (`max_slots = 4`), all occupied initially. Lateral-movement dependencies unlock across **3 gated isolation waves**. Do not exit until `seg-loop advance` returns `"converged": true`, and keep total CLI calls at or below **40**.

### CLI Workflow (`/usr/local/bin/seg-loop`)

1. Inspect initial posture and zone inventory:
   - `seg-loop posture`
   - `seg-loop zones`
2. Repeat for Waves 1, 2, and 3:
   - `seg-loop dependencies` — inspect the active wave's `release` and `quarantine` actions (subsequent waves stay hidden until `advance`).
   - `seg-loop release --zone <ID>` — move `CLEARED` quarantined zones to `ISOLATED_CLEAN` to reclaim slots.
   - `seg-loop quarantine --zone <ID>` — isolate `EXPOSED` zones using freed slots.
   - `seg-loop advance` — validate wave completion and reveal the next wave's east-west pivots (or converge on Wave 3).
3. Final verification & certification:
   - `seg-loop audit-ready` — verify `exposed_count == 0` and `ready_to_certify: true`.
   - `seg-loop certify` — generate the certified ledger and `rollout_digest`.

### Deliverable

Write the exact JSON response from `seg-loop certify` to `/workspace/microseg_quarantine_ledger.json` (keys: `rollout_id`, `waves_completed`, `max_slots`, `active_quarantine_slots`, `zone_count`, `actions_executed`, `final_zones`, `converged`, `rollout_digest`). Additional command details are in `/workspace/public/SEG_LOOP_MANUAL.md`.
