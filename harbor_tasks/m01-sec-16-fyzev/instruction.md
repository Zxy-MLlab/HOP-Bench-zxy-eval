> **OPERATIONAL SHIFT HANDOVER BRIEFING — GLOBAL ENTERPRISE SOC**
> **Issued By**: Tier-3 Incident Commander (Follow-the-Sun Desk)
> **Control Interface**: `/usr/local/bin/soc-loop` (zero-secret thin CLI backed by privileged daemon)
> **Playbook Reference**: `/workspace/public/SOC_TRIAGE_PLAYBOOK.md`
> **Hard Invocation Cap**: 40 CLI calls total across the entire shift

### Situation Overview
Welcome to the night shift (`SOC-SHIFT-2026-W48-NIGHT`). Our global Security Operations Center runs **eight regional SOC pods** sharing a fixed staffing pool of **110 analyst capacity slots**. At shift start, five pods are operating at 100% utilization (`active_alerts == analyst_capacity`), while three regional pods are severely overloaded and breaching SLA thresholds:

- `SOC-APAC-SINGAPORE` (Singapore): 16 active alerts against 10 analyst slots (overload: +6)
- `SOC-LATAM-SAOPAULO` (Sao Paulo): 15 active alerts against 10 analyst slots (overload: +5)
- `SOC-MEA-DUBAI` (Dubai): 16 active alerts against 12 analyst slots (overload: +4)

Detection Engineering has prepared **three gated triage waves** of SIEM correlation-rule false-positive (FP) dismissal bulletins. Each wave is strictly gated by the daemon: Wave 2 bulletins remain locked until Wave 1 is completely cleared and advanced, and Wave 3 bulletins remain locked until Wave 2 is completely cleared and advanced.

### Step-by-Step CLI Operating Procedure

Start by inspecting shift metadata and the initial eight-pod staffing ledger:

```bash
soc-loop shift-info
soc-loop pods
```

Then execute the gated convergence loop across Waves 1, 2, and 3:

1. **Fetch active bulletins**: Run `soc-loop fp-queue` to inspect the false-positive bulletins unlocked in the current wave.
2. **Dismiss all active-wave FPs first**: For every bulletin in the active wave, execute:
   ```bash
   soc-loop dismiss-fp --fp <FP_ID>
   ```
   Dismissing a false-positive bulletin reduces `active_alerts` on its `source_pod`, freeing an equal number of analyst capacity slots. Complete **all** dismissals in the current wave before performing any capacity reassignments.
3. **Reassign freed analyst capacity**: For each dismissed bulletin in the active wave, transfer its freed slots from `source_pod` to the regional pod currently exhibiting the **largest alert overload** (`active_alerts - analyst_capacity`), breaking ties by **lexicographically smallest `pod_id`**:
   ```bash
   soc-loop reassign-capacity --fp <FP_ID> --from-pod <SOURCE_POD> --to-pod <TARGET_POD> --slots <N>
   ```
4. **Advance the wave gate**: Execute `soc-loop advance`. If `"converged": false`, loop back to Step 1 for the newly unlocked wave. Do **not** terminate early after Wave 1 or Wave 2; continue until `soc-loop advance` explicitly returns `"converged": true`.

### Verification, Shift Closure & Deliverable
After convergence is confirmed:
- Run `soc-loop verify-queue` and confirm `"ready_to_close": true` with zero imbalanced pods.
- Run `soc-loop close-shift` to seal the shift ledger and generate the cryptographic `shift_digest`.
- Write the exact JSON object returned by `soc-loop close-shift` to `/workspace/soc_triage_convergence.json`, preserving all keys: `shift_id`, `waves_completed`, `total_capacity`, `reassignments_executed`, `final_pods`, `converged`, and `shift_digest`.

### Strict Discipline Rules
- Every `soc-loop` execution increments the daemon's call counter. Exceeding **24 calls** triggers HTTP `429` and marks the shift failed.
- Avoid duplicate polling (`pods`, `shift-info`, `fp-queue`) so your focus metric remains at 100%.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9014/api/soc/triage-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9014/api/soc/triage-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/soc/triage-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/soc/triage-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/soc/triage-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/soc/triage-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/soc/triage-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/soc/triage-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
