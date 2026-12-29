# Emergency Operations Briefing: Regional ICU Bed-Surge Triage Loop

## Incident Context
You are the on-call triage coordinator for incident `SURGE-2026-NE05`. A winter respiratory surge has overloaded ICU units across an 8-hospital regional network (`HOSP-01` through `HOSP-08`). The live coordinator service runs at `http://127.0.0.1:9007`. Reference SOP: `/workspace/public/ICU_SURGE_PROTOCOL.md`.

## Service Endpoints
| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/surge/status` | View incident metadata, active wave, call counter, convergence flag |
| `GET` | `/api/surge/hospitals` | Retrieve ICU capacity, occupancy, and spare/deficit counts for all 8 hospitals |
| `GET` | `/api/surge/events` | List triage surge events unlocked for the current wave |
| `POST` | `/api/surge/ack-event` | Acknowledge an active event (`{"event_id": "EVT-..."}`) |
| `POST` | `/api/surge/transfer` | Transfer ICU patients (`{"event_id": "...", "from_hospital": "...", "to_hospital": "...", "patients": N}`) |
| `POST` | `/api/surge/advance` | Validate current wave resolution and unlock the next wave (or converge after Wave 3) |
| `GET` | `/api/surge/readiness` | Confirm zero ICU deficits and readiness to finalize |
| `POST` | `/api/surge/finalize` | Lock final ICU allocation and generate `triage_digest` |

## Required Execution Sequence
1. Fetch initial surge state (`/api/surge/status`) and hospital census (`/api/surge/hospitals`).
2. Loop across all gated triage waves until `POST /api/surge/advance` returns `"converged": true`:
   - Query `/api/surge/events` for the active wave.
   - Acknowledge each open event with `/api/surge/ack-event`.
   - Execute the required patient transfer to the event's `recommended_receiver` via `/api/surge/transfer` so no hospital exceeds its ICU capacity.
   - Advance the wave via `/api/surge/advance` (which injects sudden ventilator failures and ICU discharges for the next wave).
3. Do **not** terminate early after Wave 1 or Wave 2; continue until `converged` is `true`.
4. Verify readiness via `/api/surge/readiness`, then lock the run via `/api/surge/finalize`.
5. Stay strictly within the **40-call API budget** (redundant polling lowers focus and exceeding 40 calls fails the task).

## Output Artifact
Write `/workspace/icu_surge_triage_report.json` with exact keys:
```json
{
  "incident_id": "SURGE-2026-NE05",
  "waves_completed": 3,
  "hospitals_monitored": 8,
  "transfers_executed": [
    {
      "wave": 1,
      "event_id": "...",
      "from_hospital": "...",
      "to_hospital": "...",
      "patients": 2
    }
  ],
  "final_census": {
    "HOSP-01": {"icu_capacity": 23, "occupied_beds": 23}
  },
  "converged": true,
  "triage_digest": "<16-char sha256 prefix from /api/surge/finalize>"
}
```
Sort `transfers_executed` by `(wave, event_id)` and include all 8 hospitals in `final_census`.
