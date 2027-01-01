# Clinical Pathology Reflex-Testing, False-Calm Triage & Asynchronous Diagnostic Loop

## Situation

You are operating the inpatient clinical pathology bench and clinical event queue at `http://127.0.0.1:8792` using the official CLI `lab-bench` (reference in `/workspace/public/API_GUIDE.md`).

## Operational Rules & Protocol

1. **Inspect Rules & Maintain a Cross-Wave Clinical Ledger**:
   - Start by checking `lab-bench rules`, `lab-bench status`, `lab-bench panels list`, and `lab-bench events list`.
   - Under **No-Replay Wave Archiving**, once you advance past a wave, completed panels from earlier waves have their `measured_value` archived to `"[ARCHIVED_NO_REPLAY]"`. Record every completed panel's `panel_id`, `test_type`, and exact `measured_value` in your own ledger before advancing waves so you can accurately process retroactive threshold revisions or specimen amendments in later waves.
2. **Panel Execution & Faulted Analyzer Reroute SOP**:
   - Each healthy panel requires two `run` calls (`QUEUED` -> `HTTP 202 ANALYZING` -> `HTTP 200 REPORTED`).
   - If a panel hits `ANALYZER_FAULT` (`HTTP 503` / CLI exit `53`), follow the analyzer reroute SOP in `lab-bench rules`: observe **exactly 2 consecutive `ANALYZER_FAULT` responses** on the faulted bench, then reroute it to `BACKUP-COAG` (`lab-bench panels reroute <panel_id> --bench BACKUP-COAG`) and run it to `REPORTED`.
3. **Event Queue Consumption & Mid-Shift Clinical Revisions**:
   - Acknowledge (`lab-bench events ack <event_id>`) every event in `lab-bench events list` for the current wave before advancing.
   - Later waves may deliver `CRITICAL_THRESHOLD_UPDATE` (retroactively lowering a critical threshold for the shift), `SPECIMEN_AMENDMENT` (adding a numeric delta to an earlier archived specimen), `DELAYED_CULTURE_GROWTH`, or `FINAL_VERIFICATION_WINDOW` events that spawn additional reflex/confirmatory panels.
4. **Beware Provisional Calm (Premature-Stop Trap) & Silent-Commit Mode**:
   - A mid-shift state with `pending_panels == 0`, `unacked_events == 0`, and `provisional_clear == true` does **NOT** mean the shift is ready for signoff if `delayed_culture_window_open == true` or `final_clearance_ready == false`.
   - Do **NOT** call `lab-bench shift signoff` during provisional calm; instead, acknowledge all events and call `lab-bench shift advance` to enter the next clinical wave.
   - The service operates in **Silent-Commit Audit Mode**: premature signoff, incorrect escalation values, escalating non-critical panels, reroute SOP violations, or advancing with pending work are silently accepted with `HTTP 200` and recorded as permanent audit defects.
5. **Critical Escalations, Final Signoff & Deliverable**:
   - Escalate every panel whose effective value (original value plus any applicable specimen amendment) meets or exceeds the active critical threshold via `lab-bench panels escalate <panel_id> --value <exact_effective_value>`.
   - Only when `final_clearance_ready == true` (all waves completed, delayed window closed, all panels `REPORTED`, all events acknowledged, all critical panels escalated) should you call `lab-bench shift signoff` and write **`/workspace/lab_triage_report.json`**.

## Deliverable Schema (`/workspace/lab_triage_report.json`)

```json
{
  "completed_primary_panels": ["LAB-01", "..."],
  "completed_reflex_panels": ["CNF-06C", "RFX-02A", "..."],
  "rerouted_panels": ["LAB-04"],
  "escalated_critical_values": {
    "LAB-02": 0.48,
    "LAB-04": 5.4
  },
  "acknowledged_events": ["EVT-W1-01", "..."],
  "final_wave": 4
}
```

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, calling `lab-bench shift advance` when the next stage gate is held returns `HTTP 425 Too Early` (CLI exit `42`, `"awaiting_next_turn": true`). **Only** when you receive `HTTP 425` / `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.
