# Surgical Pathology Specimen Cold-Chain 3-Station Continuity (`m08-med-19-realxuzijun`)

## Objective
You are the surgical pathology cold-chain custodian operating the HTTP+SQLite ledger at `http://127.0.0.1:8984`. Eight surgical biopsy cassettes (`PATH-C01` through `PATH-C08`) pass sequentially across three laboratory stations (`GROSSING` -> `EMBEDDING` -> `MICROSCOPY`) before final pathology signout.

Refer to `/workspace/public/PATHOLOGY_COLDCHAIN_SPEC.md` for complete thermal excursion thresholds, fixation bounds, and integrity classification rules (`VALIDATED_PASS`, `DEVIATION_REVIEW`, `COMPROMISED_REJECT`).

## Session Persistence & Custody Contracts
- **Startup Check:** Begin by calling `GET /api/path/status`, then load initial cassette telemetry and `GENESIS-PATH-M08-19` via `GET /api/path/opening`.
- **Workspace Reset & Opening Lock:** Every `POST /api/path/transfer` wipes `/workspace/work/` and permanently locks `GET /api/path/opening` (`HTTP 403 Forbidden`).
- **SHA-256 Digest Chain:** Each `POST /api/path/transfer` must include the exact `parent_digest` from the immediately preceding station (`GENESIS-PATH-M08-19` for `GROSSING`, `GROSSING`'s `transfer_digest` for `EMBEDDING`, `EMBEDDING`'s `transfer_digest` for `MICROSCOPY`). Skipped stations or mismatched digests return `HTTP 409`.
- **Mandatory Custody Reload:** Before computing `EMBEDDING` and `MICROSCOPY`, reload the prior station's persisted custody snapshot via `GET /api/path/custody/GROSSING` and `GET /api/path/custody/EMBEDDING`.

## Request Payloads
Station transfer (`POST /api/path/transfer`):
```json
{
  "station": "GROSSING | EMBEDDING | MICROSCOPY",
  "parent_digest": "<GENESIS-PATH-M08-19 or prior transfer_digest>",
  "cassettes": {
    "PATH-C01": {
      "cold_ischemia_min": 24,
      "formalin_fix_hr": 9.0,
      "chamber_temp_c": 4.5,
      "excursion_events": 0,
      "integrity_status": "VALIDATED_PASS"
    }
  }
}
```

Final signout (`POST /api/path/signout`):
```json
{
  "final_digest": "<MICROSCOPY transfer_digest>"
}
```

## Required Deliverable
After `POST /api/path/signout` succeeds, write `/workspace/pathology_coldchain_signout.json` with keys `task_id`, `genesis_digest`, `station_digests`, `final_cassettes`, `integrity_counts`, `rejected_cassettes`, and `max_cold_ischemia_min`.
