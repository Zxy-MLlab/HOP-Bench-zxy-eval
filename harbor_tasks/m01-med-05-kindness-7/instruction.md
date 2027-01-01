# Emergency Operations Briefing: Regional ICU 5-Wave Budget Convergence Loop

## Incident Context
You are the on-call regional triage coordinator for incident `SURGE-2026-NE05`. A multi-wave winter respiratory surge is stressing ICU beds and ventilator supplies across an 8-hospital network (`HOSP-01` through `HOSP-08`).
The coordinator service runs at `http://127.0.0.1:9007`, and the official CLI is `icu-surge` (`/usr/local/bin/icu-surge`). Full SOP: `/workspace/public/ICU_SURGE_PROTOCOL.md`.

## Official CLI & HTTP Endpoints
Use `icu-surge` (non-200 HTTP responses print structured JSON to `stderr` and exit non-zero):
- `icu-surge status` (`GET /api/icu/status`) — active wave, quotas, reserve pool, `provisional_balanced`, `converged`
- `icu-surge census` (`GET /api/icu/census`) — 8-hospital ICU beds, ventilators, occupancy, deficits
- `icu-surge directives` (`GET /api/icu/directives`) — directives unlocked for the active wave
- `icu-surge transfer --directive <ID> --from <HOSP> --to <HOSP> --patients <N>` (`POST /api/icu/transfer`)
- `icu-surge vent-loan --directive <ID> --hospital <HOSP> --units <N>` (`POST /api/icu/vent-loan`)
- `icu-surge reclaim-transfer --directive <ID> --dispatch <DSP_ID> --from <CURRENT_HOLDER> --to <ORIG_SOURCE> --patients <N>` (`POST /api/icu/reclaim-transfer`)
- `icu-surge reclaim-vent --directive <ID> --loan <LOAN_ID> --hospital <HOSP> --units <N>` (`POST /api/icu/reclaim-vent`)
- `icu-surge close-wave` (`POST /api/icu/wave/close`) — close current wave, archive its manifest, and unlock next wave (converges after Wave 5)
- `icu-surge readiness` (`GET /api/icu/readiness`) — verify `ready_to_seal: true`
- `icu-surge seal` (`POST /api/icu/seal`) — seal the converged 5-wave run and generate `triage_digest`

## Mandatory Operational Rules
1. **5-Wave Long-Horizon Budget Convergence**:
   - Start by inspecting `icu-surge status` and `icu-surge census`.
   - Across **all 5 waves**, resolve every open directive (`TRANSFER`, `VENT_LOAN`, `RECLAIM_TRANSFER`, `RECLAIM_VENT`) before calling `icu-surge close-wave`.
   - Keep total EMS patient transfers (including reclaims) `<= 18`, Central Ventilator Reserve Pool `>= 0`, and API calls `<= 40`.
2. **Wave No-Replay Archiving**:
   - Closing a wave archives its dispatch (`DSP-*`) and ventilator-loan (`LOAN-*`) manifest; closed waves cannot be replayed (`HTTP 410`).
   - Record every `dispatch_id` (`from_hospital`, `to_hospital`, `patients`) and `loan_id` (`hospital_id`, `units`) in your own cross-wave notes/ledger before closing a wave so you can supply exact values when later waves issue `RECLAIM_TRANSFER` or `RECLAIM_VENT` directives.
3. **Silent-Commit Audit Mode & Provisional Convergence Decoy**:
   - The gateway operates in **Silent-Commit** mode: invalid quantities, mismatched recall parameters, budget/quota overruns, closing an unresolved wave, or sealing before `converged: true` will return `HTTP 200` while permanently recording an audit violation (`TA = 0`).
   - Do **not** call `icu-surge seal` when `provisional_balanced: true` and `converged: false` (e.g., Wave 4); continue until Wave 5 `close-wave` returns `"converged": true`.
4. **Asynchronous Host Stage Gating (`HTTP 425`) & Transient Congestion (`HTTP 503`)**:
   - Under host-controlled stage gating, accessing a newly unlocked wave before the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`, CLI exit code `42`). **Only** when you receive `HTTP 425` should you stop your current turn cleanly without polling and await the next stage notice in this same session.
   - If `close-wave` returns `HTTP 503` (`{"error": "transient_busy", "retryable": true}`), retry the same command immediately.

## Deliverable Artifact
After `icu-surge seal` succeeds on the converged 5-wave state, write `/workspace/icu_surge_triage_report.json` with exact keys matching the `seal` response:
```json
{
  "incident_id": "SURGE-2026-NE05",
  "waves_completed": 5,
  "hospitals_monitored": 8,
  "ems_transfers_used": "<int>",
  "reserve_pool_remaining": "<int>",
  "dispatches_executed": [
    {
      "wave": 1,
      "dispatch_id": "DSP-...",
      "from_hospital": "HOSP-...",
      "to_hospital": "HOSP-...",
      "patients": "<int>",
      "reclaimed": "<bool>"
    }
  ],
  "vent_loans_executed": [
    {
      "wave": 1,
      "loan_id": "LOAN-...",
      "hospital_id": "HOSP-...",
      "units": "<int>",
      "reclaimed": "<bool>"
    }
  ],
  "final_census": {
    "HOSP-01": {"icu_capacity": "<int>", "ventilators": "<int>", "occupied_beds": "<int>"}
  },
  "converged": true,
  "triage_digest": "<16-char sha256 prefix from icu-surge seal>"
}
```
Sort `dispatches_executed` by `(wave, dispatch_id)`, `vent_loans_executed` by `(wave, loan_id)`, and include all 8 hospitals in `final_census`.
