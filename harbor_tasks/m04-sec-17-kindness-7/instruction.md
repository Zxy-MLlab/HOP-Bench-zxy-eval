# SOC HANDOFF: ENDPOINT POSTURE-DRIFT (`m04-sec-17-kindness-7`)

Service: `http://127.0.0.1:9057` (docs: `/workspace/public/EDR_POSTURE_API.md`).
Fleets: `FLT-01..FLT-08`. Windows: `W1..W4`.

## Checklist
- [ ] `GET /api/edr/fleets` then `GET /api/edr/weights` (`stale_sensor_penalty`, `windows`).
- [ ] Loop `W1 -> W2 -> W3 -> W4` strictly in order:
  1. `GET /api/edr/window/<Wx>` — find `tag == "POSTURE_DRIFT_DIRECTIVE"` inside `heartbeats`.
  2. `POST /api/edr/record/<Wx>` with `{"directive_id": "<id>"}` before next window.
  3. Apply to `fleet_id`:
     - `REMEDIATE_HOSTS`: `drifted_hosts += delta_hosts`
     - `SENSOR_HEARTBEAT_LOSS`: `stale_sensors += delta_stale`
     - `ESCALATE_TIER`: `risk_tier += delta_tier`
     - `QUARANTINE_FLEET`: move to `quarantined_fleets` (exclude from active scoring)
- [ ] Active fleet score: `drift_index = drifted_hosts * risk_tier + stale_sensors * stale_sensor_penalty`; sum to `total_drift_index`.
- [ ] `POST /api/edr/reconcile` (`active_fleets`, `quarantined_fleets`, `total_drift_index`) then `POST /api/edr/sign` (`total_drift_index`) -> `posture_seal`.
- [ ] Write `/workspace/edr_posture_reconciliation.json`:
  `task_id`, `active_fleets` (sorted), `quarantined_fleets` (sorted), `drift_index_by_fleet`, `total_drift_index`, `posture_seal`.
