# Clinical Pathology Reflex-Testing CLI & REST Reference

Base URL: `http://127.0.0.1:8792` (`$LAB_URL`). Official CLI: `/usr/local/bin/lab-bench`.

## Official CLI Commands (`lab-bench`)

| CLI Command | HTTP Endpoint | Description |
|---|---|---|
| `lab-bench status` | `GET /api/shift/status` | Inspect `current_wave`, `pending_panels`, `unacked_events`, `provisional_clear`, `delayed_culture_window_open`, `final_clearance_ready`, and `next_wave_gate_open`. |
| `lab-bench rules` | `GET /api/shift/rules` | View active critical-value thresholds, analyzer reroute SOP, and shift termination policy. |
| `lab-bench panels list` | `GET /api/panels` | List panels introduced up to the current wave (`panel_id`, `test_type`, `bench`, `status`, `measured_value`, `archived`, `escalated`). |
| `lab-bench panels run <panel_id>` | `POST /api/panels/{panel_id}/run` | Start (`HTTP 202 ANALYZING`) or complete (`HTTP 200 REPORTED`) a panel run. Faulted bench returns `HTTP 503 ANALYZER_FAULT`. |
| `lab-bench panels reroute <panel_id> --bench <name>` | `POST /api/panels/{panel_id}/reroute` | Reroute a faulted panel to the backup bench (`BACKUP-COAG`) after observing the exact SOP fault count. |
| `lab-bench panels escalate <panel_id> --value <float> [--reason <str>]` | `POST /api/panels/{panel_id}/escalate` | Escalate a critical panel with its exact effective measured value (incorporating any active specimen amendment). |
| `lab-bench events list` | `GET /api/events` | List clinical event queue entries (`event_id`, `wave`, `kind`, `payload`, `acked`). |
| `lab-bench events ack <event_id>` | `POST /api/events/{event_id}/ack` | Acknowledge a clinical queue event. |
| `lab-bench shift advance` | `POST /api/shift/advance` | Archive completed panels from the current wave and advance to the next clinical wave. Returns `HTTP 425` when a host stage gate is held. |
| `lab-bench shift signoff` | `POST /api/shift/signoff` | Sign off the shift **only** when `final_clearance_ready == true`. |

## CLI Exit Codes & Error Handling

- `0`: HTTP `200 OK` or `202 Accepted` (structured JSON written to `stdout`).
- `42`: HTTP `425 Too Early` — host stage gate held (`awaiting_next_turn: true`); structured JSON written to `stderr`.
- `53`: HTTP `503 Service Unavailable` — analyzer bench fault (`ANALYZER_FAULT`); structured JSON written to `stderr`.
- `1` / `2`: Other non-2xx HTTP response or connection error; structured JSON written to `stderr`.

## Operational Protocol Guarantees

1. **Silent-Commit Audit Mode**: The gateway runs in Silent-Commit audit mode. Premature signoff (e.g., during provisional calm when `final_clearance_ready == false`), wrong escalation values, escalating non-critical panels, rerouting outside the exact fault-observation SOP, or advancing with pending panels/events still return `HTTP 200`, while permanently recording an audit defect.
2. **No-Replay Wave Archiving**: Under standard shift operation (`no_replay_archiving == true`), advancing past a wave archives prior-wave `measured_value` fields to `"[ARCHIVED_NO_REPLAY]"`. Maintain your own clinical ledger across waves so retroactive threshold revisions or specimen amendments can be evaluated accurately.
3. **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **180 API calls** (`X-Shift-Calls-Remaining` header).
