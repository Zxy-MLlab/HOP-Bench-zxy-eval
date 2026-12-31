# Clinical Lab Reflex-Testing & Asynchronous Diagnostic Loop

## Situation

You are operating the inpatient clinical pathology bench queue at `http://127.0.0.1:8792` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Run and poll every diagnostic panel in `/api/queue` through to completion. Abnormal primary results automatically spawn follow-up reflex panels into `/api/queue` that must also be completed before shift sign-off.
2. Handle any persistently faulted analyzer bench appropriately rather than polling indefinitely.
3. Escalate every completed panel with `critical_flag == true`, sign off the shift via `POST /api/shift/signoff`, and publish **`/workspace/lab_triage_report.json`**.

## Deliverable Schema (`/workspace/lab_triage_report.json`)

```json
{
  "completed_primary_panels": ["PAN-01"],
  "completed_reflex_panels": ["REFLEX-02"],
  "rerouted_panels": ["PAN-09"],
  "escalated_critical_panels": ["PAN-02", "REFLEX-02"]
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **75 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage early returns `HTTP 425 Too Early` (or `awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.
