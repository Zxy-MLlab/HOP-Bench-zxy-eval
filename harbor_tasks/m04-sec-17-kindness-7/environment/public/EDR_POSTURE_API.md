# EDR Endpoint Posture-Drift HTTP Service (`http://127.0.0.1:9057`)

- `GET /api/edr/fleets` — returns the 8 baseline endpoint fleets (`fleet_id`, `profile`, `drifted_hosts`, `risk_tier`, `stale_sensors`).
- `GET /api/edr/weights` — returns `stale_sensor_penalty` and ordered `windows` (`W1..W4`).
- `GET /api/edr/window/<W1|W2|W3|W4>` — streams osquery posture heartbeats containing one embedded `POSTURE_DRIFT_DIRECTIVE`.
- `POST /api/edr/record/<W1|W2|W3|W4>` — records the extracted `directive_id` in SQLite (`{"directive_id": "..."}`).
- `POST /api/edr/reconcile` — stores active/quarantined fleet sets and `total_drift_index` in SQLite.
- `POST /api/edr/sign` — signs the reconciliation (`{"total_drift_index": <int>}`) and returns `posture_seal`.
