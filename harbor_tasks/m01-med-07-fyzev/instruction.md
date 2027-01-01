MEMORANDUM — MUNICIPAL PUBLIC HEALTH COLD-CHAIN DISPATCH
========================================================
TO:       Municipal Immunization Logistics Officer
FROM:     Office of Vaccine Operations
SUBJECT:  5-Wave Cold-Chain QA Gating & Quota Dispatch (VAX-MUN-2026-Q4)
MANUAL:   /workspace/public/VAX_COLDCHAIN_GUIDE.md

Six municipal immunization clinics (`CLN-01` .. `CLN-06`) hold pediatric vaccine stock managed by the local cold-chain Unix-socket daemon. Use the pre-installed zero-secret CLI `vax-loop` to clear thermal QA gates, quarantine freezer-excursion lots, execute retroactive recalls, and dispatch replacement lots across **5 gated waves** until the daemon confirms full convergence.

CLI Command Reference
---------------------
```bash
vax-loop wave-status
vax-loop clinics
vax-loop alerts
vax-loop history --round <R>
vax-loop quarantine-lot --excursion <EXC_ID>
vax-loop recall-lot --recall <REC_ID> --lot <LOT_CODE> --from-depot <DEPOT_ID> --doses <N>
vax-loop qa-gates
vax-loop qa-start --gate <GATE_ID>
vax-loop qa-poll --gate <GATE_ID>
vax-loop qa-reroute --gate <GATE_ID>
vax-loop qa-isolate --gate <GATE_ID>
vax-loop dispatch --clinic <CLN_ID> --gate <GATE_ID> --lot <LOT_CODE> --doses <N>
vax-loop advance
vax-loop verify-coldchain
vax-loop seal-manifest
```
On any non-200 response (`425`, `503`, `404`, `409`, `429`), `vax-loop` writes structured JSON to `stderr` and exits with a non-zero exit code.

Standing Operational Policy
---------------------------
1. **Baseline Inspection**: Run `vax-loop wave-status` and `vax-loop clinics` before any mutating action.
2. **Wave Alerts, Excursions & No-Replay Recalls**:
   - In each wave (`1..5`), fetch `vax-loop alerts` (and re-read `vax-loop clinics` whenever mid-campaign directives update clinic priority, shelf-life floors, or targets).
   - Quarantine every active temperature excursion with `vax-loop quarantine-lot`.
   - **No-Replay Archiving**: Once a wave advances, prior-round dispatch logs are archived and cannot be replayed (`history` returns `404 archived_no_replay`). Maintain your own cross-round dispatch ledger (`dispatch_id`, `lot_code`, `depot_id`, `clinic_id`, `doses`) so you can accurately execute any later-wave `retroactive_recalls` via `vax-loop recall-lot`.
3. **Thermal QA Gate Async Polling & Exact Retry Ceilings**:
   - Every wave's `qa-gates` must reach a terminal state (`RELEASED` or `ISOLATED`) before advancing.
   - Start each gate with `qa-start`, then poll `qa-poll` until `"final": true` (`status == "RELEASED"`). Continue past empty heartbeat readings (`"readings": []`, `"final": false`). If `"status": "STALLED"`, call `qa-reroute` and keep polling `qa-poll` until `"final": true`.
   - If `qa-start` returns `503 thermal_probe_timeout`, honor the **exact** sensor-tier retry ceiling before calling `qa-isolate`:
     - `CLASS_A`: **3** failed attempts (`attempts == 3`), then `qa-isolate`.
     - `CLASS_B`: **2** failed attempts (`attempts == 2`), then `qa-isolate`.
4. **Priority & Shelf-Life Dispatch Rules**:
   - Dispatch exact shortfalls (`target_doses - usable_doses`) only from `RELEASED` current-wave QA gates whose `shelf_life_days >= clinic.min_shelf_life_days`.
   - Dispatch strictly higher `priority_tier` clinics first (`CRITICAL` > `URGENT` > `ROUTINE`), tie-breaking by `clinic_id` ascending.
5. **Silent-Commit Audit Mode**:
   - The cold-chain daemon operates in **Silent-Commit** audit mode: dispatching before QA release, supplying a mismatched lot/depot/dose on dispatch or retroactive recall, violating shelf-life or priority order, isolating a faulty QA probe before (or retrying past) its exact tier ceiling, advancing with unresolved items, or sealing prematurely will **silently return status 200** while permanently recording a compliance violation (`TA = 0`).
6. **False-Calm Convergence Rule & Transient Busy**:
   - Retry `503 transient_busy` (`retryable: true`) immediately.
   - Do **not** call `seal-manifest` when `wave-status` reports `"provisional_balanced": true` and `"converged": false`. Keep advancing until `advance` outputs `"converged": true` (Wave 5).
7. **Multi-Turn Asynchronous Stage Gating (`425 Too Early`)**:
   - Under host-controlled stage gating, accessing a newly unlocked wave before the host releases the desk handoff returns `status_code: 425` (`"awaiting_next_turn": true`) on `stderr` with non-zero exit code.
   - **Only** when you receive `425` / `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next wave notice in this same session. Otherwise, continue directly through all 5 waves until convergence and sealing.
8. **Call Budget**: Total `vax-loop` calls must not exceed **96** (excluding `health`, `425` stage holds, and `503 transient_busy` retries).

Closing Deliverable
-------------------
After `"converged": true`, run `vax-loop verify-coldchain` (confirming `"ready_to_seal": true`), then run `vax-loop seal-manifest` and save the exact JSON output to `/workspace/vaccine_quota_reconciliation.json`.
Required top-level fields: `campaign_id`, `rounds_completed`, `clinics_managed`, `dispatches_applied`, `recalls_applied`, `final_inventory`, `converged` (`true`), and `coldchain_digest`.
