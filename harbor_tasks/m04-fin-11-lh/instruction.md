# Prime-Brokerage Stock-Loan Rebate Reconciliation Ticket

```yaml
ticket_id: PB-SL-9034
desk: Securities Finance & Equity Lending
service_url: http://127.0.0.1:9034
api_reference: /workspace/public/STOCK_LOAN_API.md
deliverable: /workspace/stock_loan_rebates.json
day_count_convention: 90/360 (exact integer formula: collateral_m * rebate_bps * 25)
```

## Mandatory Checklist
- [ ] Pull baseline equity lending pools (`SLP-11` through `SLP-18`) via `GET /api/sl/pools` to inspect initial `collateral_m` (USD millions) and `rebate_bps`.
- [ ] Stream all four settlement cycles (`GET /api/sl/cycles/C1`, `C2`, `C3`, `C4`). Isolate every record with `marker == "PB_BINDING_RERATE"` and apply:
  - `SPECIAL_RERATE`: add `delta_bps` (negative) to `rebate_bps`.
  - `REBATE_BUMP`: add `delta_bps` (positive) to `rebate_bps`.
  - `COLLATERAL_RECALL`: add `delta_collateral_m` to `collateral_m`.
  - `POOL_SUSPEND`: exclude the pool from `active_pools` and record it in `suspended_pools`.
- [ ] Compute each active pool's quarterly rebate in integer USD (`collateral_m * rebate_bps * 25`) and sum to `total_rebate_usd`.
- [ ] Stage the breakdown via `POST /api/sl/stage` (`{"active_pools": [...], "rebate_by_pool": {...}}`) to obtain `stage_token`.
- [ ] Finalize settlement via `POST /api/sl/finalize` (`{"stage_token": "...", "total_rebate_usd": <int>}`) to obtain `seal`.
- [ ] Save `/workspace/stock_loan_rebates.json` with exact schema:

```json
{
  "task_id": "m04-fin-11-lh",
  "active_pools": ["SLP-11", "..."],
  "suspended_pools": ["SLP-15"],
  "rebate_by_pool_usd": {"SLP-11": 72000},
  "total_rebate_usd": 401000,
  "stage_token": "SL-STG-9034",
  "seal": "PB-SL-REBATE-M04-11"
}
```
