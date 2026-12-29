# COMMODITY FUTURES MARGIN-POOL REBALANCING RUNBOOK (`CMX-POOL-2026-Q4`)

## SYSTEM INTERFACE: `/usr/local/bin/fut-rebal`

Operate the clearing-house margin pool strictly through the `fut-rebal` CLI (additional examples in `/workspace/public/MARGIN_CLI_REFERENCE.md`). Eight clearing members participate across 3 gated rebalancing rounds:
- `CM-11` (Ironclad Commodities Clearing)
- `CM-12` (Valkyrie Energy Futures)
- `CM-13` (Meridian Metals Desk)
- `CM-14` (Boreal Agri Derivatives)
- `CM-15` (Caspian Crude Clearing)
- `CM-16` (Pampas Grain Exchange)
- `CM-17` (Copperbelt Futures Corp)
- `CM-18` (Pacific LNG Clearing)

### COMMAND REFERENCE

| Invocation | Operation | Notes |
| :--- | :--- | :--- |
| `fut-rebal rules` | Query pool parameters | Returns 50% ratio rule, `max_rounds = 3`, `call_budget = 40` |
| `fut-rebal pool` | Inspect member ledger | Shows `gross_exposure_k`, `posted_margin_k`, `stale_flag`, `status` |
| `fut-rebal disqualify <MEMBER_ID>` | Remove stale member | Required whenever an active member has `stale_flag == 1` |
| `fut-rebal call-margin --round <N> --calls-json '<MAP>'` | Post top-up calls | Map each under-margined active member to `gross_exposure_k // 2 - posted_margin_k` |
| `fut-rebal advance` | Gate to next round | Unlocks Round 2 & Round 3 variation-margin shocks + stale flags; sets `converged: true` after Round 3 |
| `fut-rebal close` | Seal converged pool | Rejected with exit status 1 until `converged` is `true` |

### EXECUTION PROTOCOL

```bash
# Phase 0: Baseline discovery
fut-rebal rules
fut-rebal pool

# Phase 1..3: Repeat until `fut-rebal advance` returns `"converged": true`
#   1) Disqualify any ACTIVE member where stale_flag == 1
#   2) Compute deficit_k = max(0, gross_exposure_k // 2 - posted_margin_k)
#   3) Submit non-zero deficits via `fut-rebal call-margin --round <N> --calls-json '{...}'`
#   4) Run `fut-rebal advance` and inspect `"converged"`

# Phase 4: Final seal
fut-rebal close
```

### TERMINATION & BUDGET INVARIANTS

- **NO EARLY EXIT**: Rounds 2 and 3 introduce late variation-margin outflows, exposure spikes, and stale-bid flags that remain hidden until `fut-rebal advance` executes. Stopping before `converged: true` fails verification.
- **40-CALL CEILING**: Every `fut-rebal` command consumes 1 daemon call. Exceeding 40 calls triggers HTTP 429 and fails the task.
- **FINAL ARTIFACT**: Save `/workspace/futures_margin_rebalance.json` matching the `fut-rebal close` payload:

```json
{
  "pool_id": "CMX-POOL-2026-Q4",
  "rounds_executed": 3,
  "active_members": ["CM-11", "..."],
  "disqualified_members": ["..."],
  "total_margin_called_k": 0,
  "final_active_posted_k": 0,
  "converged": true,
  "closed": true,
  "rebalance_checksum": "<16-char hex>"
}
```
