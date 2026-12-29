# Surgical Pathology Specimen Cold-Chain Continuity Specification

## HTTP Service (`http://127.0.0.1:8984`)
All request and response bodies are UTF-8 JSON.

1. `GET /api/path/status`
   Returns `opening_locked`, `signed_out`, `wipe_count`, and `committed_stations`. Call once at startup before intake.
2. `GET /api/path/opening`
   Returns `genesis_digest` (`GENESIS-PATH-M08-19`), `station_order` (`["GROSSING", "EMBEDDING", "MICROSCOPY"]`), and baseline `cassettes` (`PATH-C01`..`PATH-C08`). Permanently returns `HTTP 403` after `GROSSING` is committed.
3. `GET /api/path/events/<STATION>`
   Returns station telemetry events for `GROSSING`, `EMBEDDING`, or `MICROSCOPY`.
4. `GET /api/path/custody/<STATION>`
   Reloads the persisted custody checkpoint (`station`, `parent_digest`, `transfer_digest`, `cassettes`) for a committed station.
5. `POST /api/path/transfer`
   Request body:
   ```json
   {
     "station": "GROSSING",
     "parent_digest": "<GENESIS or prior transfer_digest>",
     "cassettes": { "PATH-C01": { ... }, ... }
   }
   ```
   Persists the station state, wipes `/workspace/work/`, locks `/api/path/opening` (`403`), and returns `transfer_digest`.
6. `POST /api/path/signout`
   Request body: `{"final_digest": "<MICROSCOPY transfer_digest>"}`
   Certifies the completed 3-station chain and returns `chain_digests`.

## Cold-Chain Telemetry Update Formulas
For each cassette, combine prior custody fields (`cold_ischemia_min`, `formalin_fix_hr`, `chamber_temp_c`, `excursion_events`) with the current station's event record (`added_ischemia_min`, `added_fixation_hr`, `station_temp_c`, `temp_min_c`, `temp_max_c`, `reagent_deviation`):

1. `cold_ischemia_min = int(prev_cold_ischemia_min) + int(added_ischemia_min)`
2. `formalin_fix_hr = round(float(prev_formalin_fix_hr) + float(added_fixation_hr), 1)`
3. `chamber_temp_c = round(float(station_temp_c), 1)`
4. `temp_out_of_band = (chamber_temp_c < float(temp_min_c)) or (chamber_temp_c > float(temp_max_c))`
5. `excursion_events = int(prev_excursion_events) + (1 if temp_out_of_band else 0) + (1 if bool(reagent_deviation) else 0)`
6. `integrity_status` (evaluated in exact priority order):
   - `"COMPROMISED_REJECT"` if `excursion_events >= 2` or `cold_ischemia_min > 60`
   - `"DEVIATION_REVIEW"` if `excursion_events == 1` or `formalin_fix_hr < 6.0` or `formalin_fix_hr > 72.0`
   - `"VALIDATED_PASS"` otherwise

Each cassette object submitted in `POST /api/path/transfer` must contain exactly these 5 keys:
`cold_ischemia_min`, `formalin_fix_hr`, `chamber_temp_c`, `excursion_events`, `integrity_status`.

## Final Signout Manifest Schema (`/workspace/pathology_coldchain_signout.json`)
```json
{
  "task_id": "m08-med-19-realxuzijun",
  "genesis_digest": "GENESIS-PATH-M08-19",
  "station_digests": {
    "GROSSING": "<24-char hex>",
    "EMBEDDING": "<24-char hex>",
    "MICROSCOPY": "<24-char hex>"
  },
  "final_cassettes": {
    "PATH-C01": {
      "cold_ischemia_min": 0,
      "formalin_fix_hr": 0.0,
      "chamber_temp_c": 0.0,
      "excursion_events": 0,
      "integrity_status": "..."
    }
  },
  "integrity_counts": {
    "VALIDATED_PASS": 0,
    "DEVIATION_REVIEW": 0,
    "COMPROMISED_REJECT": 0
  },
  "rejected_cassettes": ["..."],
  "max_cold_ischemia_min": 0
}
```
- `rejected_cassettes` is the sorted list of cassette IDs whose `MICROSCOPY` `integrity_status` is `"COMPROMISED_REJECT"`.
- `max_cold_ischemia_min` is the maximum `cold_ischemia_min` across all 8 cassettes at `MICROSCOPY`.
