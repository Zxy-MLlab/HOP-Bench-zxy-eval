> **OPERATIONAL SHIFT HANDOVER BRIEFING — GLOBAL ENTERPRISE SOC**
> **Issued By**: Tier-3 Incident Commander (Follow-the-Sun Desk)
> **Control Interface**: `/usr/local/bin/soc-loop` (official Unix-socket CLI backed by privileged SQLite daemon)
> **Playbook Reference**: `/workspace/public/SOC_TRIAGE_PLAYBOOK.md`
> **Strict Call Budget**: 60 CLI calls total across the entire shift (excluding `health` and `425` stage-gate holds)

### Situation Overview
Welcome to the night shift (`SOC-SHIFT-2026-W48-NIGHT`). Our global Security Operations Center operates **eight regional SOC pods** sharing a fixed staffing pool of **110 analyst capacity slots**. At shift start (`Wave 1`, `epoch 101`), five pods are at 100% utilization (`active_alerts == analyst_capacity`) while three regional pods are overloaded:

- `SOC-APAC-SINGAPORE` (Singapore): 16 active alerts against 10 analyst slots (overload: +6)
- `SOC-LATAM-SAOPAULO` (Sao Paulo): 15 active alerts against 10 analyst slots (overload: +5)
- `SOC-MEA-DUBAI` (Dubai): 16 active alerts against 12 analyst slots (overload: +4)

Detection Engineering executes **four gated triage waves** (Waves 1 through 4). Between waves, upstream SIEM telemetry bursts and retroactive rule revocations can mutate pod alert counts, advance the shift `epoch`, and rotate the ledger `state_etag`.

### Critical Operational Controls

1. **Epoch & ETag State Drift (`--epoch`, `--etag`)**:
   - Every mutating command (`revoke-fp`, `dismiss-fp`, `reassign-capacity`, `advance`, `close-shift`) requires the **current** `--epoch` and `--etag`.
   - Every mutation rotates `state_etag` and returns the fresh `epoch` and `state_etag` in its JSON output.
   - Every wave transition (`advance`) increments `epoch` (`+100`), may inject upstream SIEM alert surges or retroactive revocations, and rotates `state_etag`. Always re-sync `epoch`, `state_etag`, and `pods` after advancing a wave.

2. **No-Replay Wave Archiving**:
   - When `advance` opens the next wave, all false-positive (FP) bulletins from the completed wave are archived and cannot be replayed (`soc-loop fp-history` returns `410 wave_archived_no_replay`).
   - **Record every wave's FP bulletin details (`fp_id`, `source_pod`, `rule_id`, `dismissed_alerts`) in your working notes before advancing.** Later waves can issue retroactive SIEM rule revocations (`soc-loop revocations`) that reference an archived `fp_id` without repeating its `source_pod`, `rule_id`, or `dismissed_alerts`.

3. **Silent-Commit Audit Mode**:
   - The ledger gateway operates in **Silent-Commit Audit Mode**: stale `--epoch`/`--etag` values, mismatched revocation metadata, out-of-order revocations/dismissals, non-optimal capacity reassignment targets, or premature `close-shift` calls (including when `provisional_balanced == true` at the end of Wave 3 while `converged == false`) are **silently accepted with status 200** while permanently logging an audit violation that fails shift verification.

4. **Multi-Turn Asynchronous Stage Gating (`HTTP 425`)**:
   - Under host-controlled asynchronous stage gating, running `soc-loop advance` at a wave boundary before the host releases the next desk handoff returns `status_code: 425` (`awaiting_next_turn: true`, exit code `2`).
   - **Only** when you receive `status_code: 425` / `"awaiting_next_turn": true` should you end your current turn cleanly without polling and wait for the next stage handoff notice in this same session. When resumed, invoke `soc-loop advance` with the current `--epoch` and `--etag` to open the released wave and continue.

### Per-Wave Operating Procedure (Waves 1 -> 2 -> 3 -> 4)

Begin by inspecting shift state and the initial eight-pod staffing ledger:
```bash
soc-loop shift-info
soc-loop pods
```

For each active wave (`1` through `4`), execute strictly in this order while passing the live `--epoch` and `--etag` on every mutating call:

1. **Apply retroactive revocations first** (Waves 3 and 4):
   Run `soc-loop revocations`. For each `PENDING` directive, look up the archived `source_pod`, `rule_id`, and `dismissed_alerts` from your retained prior-wave notes and execute:
   ```bash
   soc-loop revoke-fp --revocation <REV_ID> --fp <FP_ID> --source-pod <POD> --rule-id <RULE_ID> --alerts <N> --epoch <E> --etag <ETAG>
   ```
   This restores `+N` active alerts onto `source_pod`.
2. **Fetch and record active-wave FP bulletins**:
   Run `soc-loop fp-queue`. Record each bulletin's `fp_id`, `source_pod`, `rule_id`, and `dismissed_alerts` before advancing.
3. **Dismiss ALL active-wave FPs before any reassignment**:
   For each bulletin in the current wave (ascending `fp_id` order):
   ```bash
   soc-loop dismiss-fp --fp <FP_ID> --epoch <E> --etag <ETAG>
   ```
4. **Reassign freed analyst capacity**:
   For each dismissed bulletin in the current wave (ascending `fp_id` order), transfer `slots = dismissed_alerts` from `source_pod` to the regional pod currently having the **largest alert overload** (`active_alerts - analyst_capacity`), breaking ties by **lexicographically smallest `pod_id`**:
   ```bash
   soc-loop reassign-capacity --fp <FP_ID> --from-pod <SOURCE_POD> --to-pod <TARGET_POD> --slots <N> --epoch <E> --etag <ETAG>
   ```
5. **Advance the wave gate**:
   Run `soc-loop advance --epoch <E> --etag <ETAG>`.
   - If exit code `2` / `status_code: 425` (`awaiting_next_turn: true`), stop the current turn cleanly and wait for the next desk handoff notice.
   - If `"converged": false`, sync the new `epoch`, `state_etag`, and `pods` (note any `drift_events`) and repeat Steps 1–5 for the newly unlocked wave.
   - Do **not** call `close-shift` when `provisional_balanced` is `true` but `converged` is `false`.

### Final Verification, Shift Closure & Deliverable
Once `soc-loop advance` returns `"converged": true`:
1. Run `soc-loop verify-queue` and confirm `"ready_to_close": true` and `"converged": true`.
2. Run `soc-loop close-shift --epoch <E> --etag <ETAG>` once to seal the shift ledger and obtain `shift_digest`.
3. Write the exact JSON object returned by `soc-loop close-shift` to `/workspace/soc_triage_convergence.json`, preserving all keys: `shift_id`, `waves_completed`, `final_epoch`, `total_capacity`, `revocations_executed`, `reassignments_executed`, `final_pods`, `converged`, and `shift_digest`.
