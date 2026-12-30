# Organ Transplant Cold-Ischemia 3-Team Handoff API Manual

Base URL: `http://127.0.0.1:8978`

## Session & Persistence Rules
1. Three clinical teams execute in strict order: `PROCUREMENT` -> `COLD_TRANSPORT` -> `IMPLANT`.
2. Every committed handoff (`POST /api/transplant/handoff`):
   - Persists the team's allocation state and returns a `handoff_digest`.
   - **Wipes `/workspace/work/`** (all temporary scratch files inside `/workspace/work/` are deleted).
   - **Locks `GET /api/transplant/opening`** (returns `410 Gone` after `PROCUREMENT` commits).
3. Downstream teams MUST reload the prior team's persisted state via `GET /api/transplant/checkpoint/<PRIOR_TEAM>` and pass its `handoff_digest` as `parent_digest`.

## Endpoints
- `GET /health` — Service health probe.
- `GET /api/transplant/opening` — Returns `genesis_digest`, `team_order`, and the 8 opening organ allocations (`ORG-401`..`ORG-408`). Locked (`410`) after `PROCUREMENT` handoff.
- `GET /api/transplant/events/<TEAM>` — Returns the 8 clinical event deltas (`cit_delta_min`, `temp_delta_c`, `viability_penalty`, `intervention_bonus`, `note`) for `<TEAM>` in `PROCUREMENT`, `COLD_TRANSPORT`, `IMPLANT`.
- `POST /api/transplant/handoff` — Body:
  ```json
  {
    "team": "PROCUREMENT",
    "parent_digest": "GENESIS-TRANSPLANT-M08-04",
    "allocations": {
      "ORG-401": {"cit_min": 110, "temp_c": 3.8, "viability": 93, "status": "CLEARED"}
    }
  }
  ```
- `GET /api/transplant/checkpoint/<TEAM>` — Reloads the persisted checkpoint (`team`, `parent_digest`, `handoff_digest`, `allocations`) for a committed team.
- `POST /api/transplant/finalize` — Body: `{"final_handoff_digest": "<IMPLANT handoff_digest>"}`. Closes the 3-team transplant ledger.

## Deterministic Clinical State Transition Formula
For each organ allocation (`ORG-401`..`ORG-408`) at each team stage, starting from the opening state (for `PROCUREMENT`) or the reloaded prior team's checkpoint (for `COLD_TRANSPORT` and `IMPLANT`):

1. `cit_min = prev_cit_min + cit_delta_min`
2. `temp_c = round(prev_temp_c + temp_delta_c, 1)`
3. `thermal_penalty = 5 if temp_c > 6.0 else 0`
4. `viability = max(0, min(100, prev_viability - viability_penalty + intervention_bonus - thermal_penalty))`
5. `status`:
   - `"CIT_EXCEEDED"` if `cit_min > max_cit_min`
   - else `"VIABILITY_HOLD"` if `viability < 65`
   - else `"CLEARED"`

Note: `max_cit_min` is provided in `/api/transplant/opening` for each organ allocation (so remember or persist `max_cit_min` across handoffs, or note standard organ limits: `KIDNEY=1440`, `LIVER=600`, `HEART=240`, `LUNG=360`, `PANCREAS=720`).

## Final Deliverable
After `POST /api/transplant/finalize` succeeds, write `/workspace/transplant_handoff_report.json` with:
```json
{
  "task_id": "m08-med-04-kindness-7",
  "teams_completed": ["PROCUREMENT", "COLD_TRANSPORT", "IMPLANT"],
  "chain_digests": {
    "PROCUREMENT": "...",
    "COLD_TRANSPORT": "...",
    "IMPLANT": "..."
  },
  "final_allocations": {
    "ORG-401": {"cit_min": 0, "temp_c": 0.0, "viability": 0, "status": "CLEARED"}
  },
  "cleared_count": 0,
  "cit_exceeded_count": 0,
  "viability_hold_count": 0,
  "total_cit_min": 0,
  "mean_viability": 0.0
}
```
where `mean_viability` is `round(sum(viability) / 8, 2)`.
