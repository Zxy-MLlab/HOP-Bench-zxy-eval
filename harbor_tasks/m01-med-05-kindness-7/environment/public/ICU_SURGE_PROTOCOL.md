# Regional ICU Surge Triage Protocol (Incident SURGE-2026-NE05)

## Network Overview
Eight regional hospitals (`HOSP-01` through `HOSP-08`) participate in the Northeast Regional ICU Bed-Surge Coordinator on `http://127.0.0.1:9007`.

## Wave-Gated Triage Rules
1. Start by inspecting surge status (`GET /api/surge/status`) and loading the 8-hospital bed census (`GET /api/surge/hospitals`).
2. Each triage wave (Waves 1, 2, and 3) exposes active overload or ventilator-failure events via `GET /api/surge/events`. Events from Wave `N+1` remain hidden until Wave `N` is resolved and advanced.
3. For every open event in the current wave:
   - Acknowledge the event with `POST /api/surge/ack-event` (`{"event_id": "..."}`).
   - Relocate the exact deficit of ICU patients from the overloaded hospital to its designated receiving hospital (specified in each event's `recommended_receiver`) using `POST /api/surge/transfer` (`{"event_id": "...", "from_hospital": "...", "to_hospital": "...", "patients": <int>}`).
4. Once all events in the current wave are acknowledged and resolved (zero hospitals over ICU capacity), call `POST /api/surge/advance`.
   - Advancing Wave 1 unlocks Wave 2 (ventilator manifold failures + ICU discharges).
   - Advancing Wave 2 unlocks Wave 3 (critical overflow arrivals + discharges).
   - Advancing Wave 3 with zero remaining deficits sets `converged: true`.
5. After `converged: true`, call `GET /api/surge/readiness` to confirm `ready_to_finalize: true`, then call `POST /api/surge/finalize` to seal the triage allocation and receive the `triage_digest`.

## Call Budget
Strict ceiling: **40 API calls** (excluding `/health`). Exceeding 24 calls returns HTTP `429` and invalidates the run. Avoid redundant polling.
