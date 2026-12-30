# Zero-Day Patch Fleet 3-Ring Canary Rollout Runbook

Service base URL: `http://127.0.0.1:8987`
Incident: `CVE-2026-41892` emergency kernel/ingress patch deployment across 8 production clusters (`CLU-USW1`, `CLU-USE2`, `CLU-EUW1`, `CLU-EUC1`, `CLU-APS1`, `CLU-APNE1`, `CLU-SAE1`, `CLU-AFW1`).

## API Endpoints

- `GET /api/patch/opening`
  Returns `genesis_digest` and the initial `fleet_state` for all 8 clusters. Permanently returns `410 Gone` once the `CANARY` ring handoff is committed.
- `GET /api/patch/ring/<RING>/directives`
  Returns the ordered list of rollout directives for the currently active ring (`CANARY`, `REGIONAL`, or `GLOBAL`). Returns `409 Conflict` if `<RING>` is not the active ring.
- `POST /api/patch/handoff`
  Body:
  ```json
  {
    "ring": "CANARY | REGIONAL | GLOBAL",
    "parent_digest": "<genesis_digest or prior ring handoff_digest>",
    "fleet_state": { "<cluster_id>": { ... } }
  }
  ```
  Persists the ring checkpoint in SQLite, computes a SHA-256 `handoff_digest`, locks `/api/patch/opening`, and wipes `/workspace/work/`.
- `GET /api/patch/checkpoint/<RING>`
  Reloads the persisted `fleet_state`, `parent_digest`, and `handoff_digest` for a committed ring.
- `POST /api/patch/finalize`
  Body: `{"final_handoff_digest": "<GLOBAL handoff_digest>"}`.
  Closes the rollout ledger and returns `rollout_seal`.

## State Transition Rules

Process a ring's `directives` strictly in ascending `seq` order starting from the prior ring's `fleet_state` (or opening `fleet_state` for `CANARY`). Track a per-ring boolean `rolled_back` (initially `False` for each cluster at the start of each ring):

1. `APPLY_PATCH`:
   - `nodes_patched = min(nodes_total, nodes_patched + delta_nodes)`
   - `error_budget_pct = max(0.0, round(error_budget_pct - budget_cost_pct, 2))`
2. `ROLLBACK_WAVE`:
   - `nodes_patched = max(0, nodes_patched - delta_nodes)`
   - `error_budget_pct = min(100.0, round(error_budget_pct + budget_recovery_pct, 2))`
   - `rolled_back = True`
3. `HOTFIX_MITIGATE`:
   - `error_budget_pct = min(100.0, round(error_budget_pct + budget_recovery_pct, 2))`
4. `STALE_PROBE` and `ADVISORY_NOTE`:
   - Ignore completely.

After applying all directives for the ring, recompute `rollout_state` and `cve_mitigated` for every cluster:
- If `error_budget_pct < slo_floor_pct`:
  - `rollout_state = "HALTED_BREACH"`, `cve_mitigated = False`
- Else if `rolled_back` and `nodes_patched < nodes_total`:
  - `rollout_state = "ROLLED_BACK"`, `cve_mitigated = False`
- Else if `nodes_patched >= nodes_total`:
  - `rollout_state = "PATCHED"`, `cve_mitigated = True`
- Else if `nodes_patched > 0`:
  - `rollout_state = "CANARY_ACTIVE"`, `cve_mitigated = False`
- Else:
  - `rollout_state = "PENDING"`, `cve_mitigated = False`

## Final Deliverable Schema (`/workspace/patch_rollout_summary.json`)

```json
{
  "task_id": "m08-sec-07-kindness-7",
  "cve_id": "CVE-2026-41892",
  "ring_digests": {
    "CANARY": "<24-hex>",
    "REGIONAL": "<24-hex>",
    "GLOBAL": "<24-hex>"
  },
  "final_fleet_state": { "<cluster_id>": { ... } },
  "mitigated_clusters": ["..."],
  "breached_clusters": ["..."],
  "rolled_back_clusters": ["..."],
  "total_nodes_patched": 0,
  "total_nodes_fleet": 0,
  "rollout_seal": "<seal from /api/patch/finalize>"
}
```
All cluster lists (`mitigated_clusters`, `breached_clusters`, `rolled_back_clusters`) must be sorted alphabetically.
