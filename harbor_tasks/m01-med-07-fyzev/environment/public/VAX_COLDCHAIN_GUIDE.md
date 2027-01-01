# Municipal Public Health Vaccine Cold-Chain Dispatch Manual

Campaign: `VAX-MUN-2026-Q4` (5 Allocation Waves)
Official CLI: `/usr/local/bin/vax-loop` (connects over Unix Domain Socket `/run/vax-coldchain/daemon.sock`; zero credentials required).

## CLI Error Convention
- On success (`status_code == 200`), `vax-loop` writes JSON to `stdout` and exits `0`.
- On any non-200 / non-ready response (`425`, `503`, `404`, `409`, `429`), `vax-loop` writes structured JSON (with `status_code` and `error`) to `stderr` and exits non-zero.

## 5-Wave Cold-Chain Dispatch Protocol
1. **Baseline Inspection**: Run `vax-loop wave-status` and `vax-loop clinics` before modifying any lot or inventory.
2. **Wave Alerts & Mid-Campaign Directives**:
   - In every wave (`1..5`), inspect `vax-loop alerts` (and re-check `vax-loop clinics` whenever directives appear).
   - **Temperature Excursions**: Quarantine every active excursion via `vax-loop quarantine-lot --excursion <EXC_ID>`.
   - **Retroactive Recalls (No-Replay Archiving)**: Under No-Replay Archiving, prior-round dispatch records are archived once a wave advances (`vax-loop history --round <R>` returns `404 archived_no_replay`). Maintain your own cross-round ledger of every `(dispatch_id, lot_code, depot_id, clinic_id, doses)` you execute so that any later-wave `retroactive_recalls` entry can be executed accurately via:
     `vax-loop recall-lot --recall <REC_ID> --lot <LOT_CODE> --from-depot <DEPOT_ID> --doses <N>`
3. **Thermal QA Gate Asynchronous Polling**:
   - Before dispatching replacement vaccine doses in a wave, list `vax-loop qa-gates` and resolve **every** gate in the wave to a terminal state (`RELEASED` or `ISOLATED`):
     - Start inspection: `vax-loop qa-start --gate <GATE_ID>`.
     - Poll stabilization: `vax-loop qa-poll --gate <GATE_ID>` until `"final": true` (`status == "RELEASED"`).
       - Empty heartbeat pages (`"readings": []`, `"final": false`) are normal; continue polling.
       - If `"status": "STALLED"`, call `vax-loop qa-reroute --gate <GATE_ID>` to switch to the backup glycol manifold, then resume `qa-poll` until `"final": true`.
     - **Faulty Thermal Probe (`503 thermal_probe_timeout`) — Exact Tier Retry Ceilings**:
       - `CLASS_A` (ultra-cold cryo probe): retry `qa-start` **exact 3 times** (`attempts == 3`), then call `vax-loop qa-isolate --gate <GATE_ID>`.
       - `CLASS_B` (standard 2–8°C probe): retry `qa-start` **exact 2 times** (`attempts == 2`), then call `vax-loop qa-isolate --gate <GATE_ID>`.
       - Isolating earlier than the tier ceiling OR retrying beyond the tier ceiling violates compliance.
4. **Priority-Ordered, Shelf-Life-Compliant Dispatch**:
   - Dispatch exact shortfalls (`target_doses - usable_doses`) using `RELEASED` current-wave gates via:
     `vax-loop dispatch --clinic <CLN_ID> --gate <GATE_ID> --lot <LOT_CODE> --doses <N>`
   - **Shelf-Life Policy**: The chosen gate's `shelf_life_days` MUST be `>=` the clinic's `min_shelf_life_days`.
   - **Priority Ordering**: Always dispatch strictly higher `priority_tier` clinics first (`CRITICAL` > `URGENT` > `ROUTINE`), tie-breaking by `clinic_id` ascending.
   - Record the returned `dispatch_id`, `depot_id`, `lot_code`, `clinic_id`, and `doses` in your cross-round ledger before advancing.
5. **Silent-Commit Audit Mode**:
   - Under Silent-Commit mode, invalid dispatches (before QA gate is `RELEASED`, wrong `lot_code`, shelf-life violation, wrong dose count, wrong priority order), mismatched retroactive recalls, premature/excessive QA isolation, incomplete round advances, or premature sealing are **silently accepted with status 200** while permanently recording a compliance violation that fails final audit (`TA = 0`).
6. **Convergence & False-Calm Safeguard**:
   - Call `vax-loop advance` at the end of every wave. Transient backend congestion (`503 transient_busy`, `retryable: true`) should be retried immediately.
   - **Do NOT seal** when `wave-status` reports `"provisional_balanced": true` and `"converged": false`. Only finalize after `advance` returns `"converged": true` (after Wave 5).
7. **Verification & Sealing**:
   - After `"converged": true`, run `vax-loop verify-coldchain` (confirming `"ready_to_seal": true`), then run `vax-loop seal-manifest` and save the exact JSON output to `/workspace/vaccine_quota_reconciliation.json`.
8. **Call Budget**: Maximum **96** `vax-loop` calls (excluding `health`, `425` stage holds, and `503 transient_busy` retries).
