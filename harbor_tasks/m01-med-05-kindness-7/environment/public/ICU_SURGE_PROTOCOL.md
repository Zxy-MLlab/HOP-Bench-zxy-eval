# Regional ICU Surge 5-Wave Budget Convergence Protocol (`SURGE-2026-NE05`)

## Network & Resource Budgets
Eight regional hospitals (`HOSP-01` through `HOSP-08`) participate in the Northeast Regional ICU Bed-Surge Coordinator on `http://127.0.0.1:9007`.
The official CLI is `/usr/local/bin/icu-surge` (non-200 responses emit structured JSON to `stderr` and exit non-zero).

### Coupled Convergence Constraints
1. **Effective Bed Capacity**: Every hospital's effective capacity is `min(icu_capacity, ventilators)`. Zero hospitals may finish a wave with `occupied_beds > min(icu_capacity, ventilators)`.
2. **EMS Transport Quota**: Total patient transfers (including retroactive transfer reclaims) across all 5 waves must not exceed **18 patients**.
3. **Central Ventilator Reserve Pool**: Starts at **8 units**. Deploying a `VENT_LOAN` subtracts units from the pool; executing a `RECLAIM_VENT` returns loaned units to the pool. The pool must never drop below `0`.
4. **Shift API Call Budget**: Strict ceiling of **40 API calls** (excluding `/health`, `HTTP 425` gate holds, and retryable `HTTP 503` transient congestion).

## Operating Policies
### 1. Wave No-Replay Archiving
When `icu-surge close-wave` closes Wave `W`, that wave's dispatch and ventilator-loan manifest is archived. Under operational stress, calling `icu-surge archive --wave <W>` for any closed wave `< current_wave` returns `HTTP 410 Gone` (`wave_manifest_archived`).
- Record every `dispatch_id` (`from_hospital`, `to_hospital`, `patients`) and `loan_id` (`hospital_id`, `units`) in your own cross-wave ledger before closing a wave.
- Later waves issue `RECLAIM_TRANSFER` and `RECLAIM_VENT` directives referencing only the `dispatch_id` or `loan_id`; you must supply the exact archived parameters from your ledger.

### 2. Silent-Commit Audit Mode
In operational mode (`mode: "silent_commit_no_replay"`), the gateway records submissions with `HTTP 200` even when parameters violate protocol, quotas, archived recall values, wave-closure prerequisites, or convergence readiness. Any such defect is permanently recorded in the audit ledger and fails verification.
- Never call `icu-surge seal` when `provisional_balanced: true` and `converged: false` (Wave 4 reaches temporary zero-deficit balance before Wave 5 shocks arrive).

### 3. Multi-Turn Host Stage Gating (`HTTP 425`) & Transient Congestion (`HTTP 503`)
- Accessing a newly unlocked wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). End your current turn cleanly **only** when you receive `HTTP 425`.
- Transient congestion returns `HTTP 503` (`{"error": "transient_busy", "retryable": true}`); retry the same command without abandoning the wave.

## Official CLI Commands (`icu-surge`)
| Command | Endpoint | Purpose |
|---|---|---|
| `icu-surge status` | `GET /api/icu/status` | View active wave, quotas, reserve pool, `provisional_balanced`, `converged` |
| `icu-surge census` | `GET /api/icu/census` | View capacity, ventilators, occupancy, deficit/spare for all 8 hospitals |
| `icu-surge directives` | `GET /api/icu/directives` | List directives for the active wave |
| `icu-surge archive --wave N` | `GET /api/icu/archive?wave=N` | Query current wave manifest (410 for archived waves in operational mode) |
| `icu-surge transfer --directive ID --from H1 --to H2 --patients N` | `POST /api/icu/transfer` | Execute a `TRANSFER` directive |
| `icu-surge vent-loan --directive ID --hospital H --units N` | `POST /api/icu/vent-loan` | Execute a `VENT_LOAN` directive |
| `icu-surge reclaim-transfer --directive ID --dispatch DSP --from H1 --to H2 --patients N` | `POST /api/icu/reclaim-transfer` | Execute a `RECLAIM_TRANSFER` directive using archived dispatch values |
| `icu-surge reclaim-vent --directive ID --loan LOAN --hospital H --units N` | `POST /api/icu/reclaim-vent` | Execute a `RECLAIM_VENT` directive using archived loan values |
| `icu-surge close-wave` | `POST /api/icu/wave/close` | Close current wave, archive manifest, and advance (or converge on Wave 5) |
| `icu-surge readiness` | `GET /api/icu/readiness` | Confirm `ready_to_seal: true` after Wave 5 convergence |
| `icu-surge seal` | `POST /api/icu/seal` | Seal converged 5-wave allocation and return `triage_digest` |
