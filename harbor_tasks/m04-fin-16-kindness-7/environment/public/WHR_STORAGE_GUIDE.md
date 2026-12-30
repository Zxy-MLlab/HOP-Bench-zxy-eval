# Warehouse Receipt Storage-Accrual Tariff Guide

Use the `whr-stream` CLI binary to query the commodity custody archive.
Eight warehouse receipts (`WHR-101` .. `WHR-108`) accrue storage rent over four monthly archive streams (`M1` .. `M4`).

- Routine vault scans have `record_type == "VAULT_TALLY_LOG"` and do not alter billing.
- Binding custody orders have `record_type == "WAREHOUSE_CUSTODY_DIRECTIVE"`:
  - `PARTIAL_LOADOUT`: adjust `metric_tons` by `delta_tons`.
  - `GRADE_DOWNGRADE`: update `grade_tier` to `new_grade`.
  - `WARRANT_CANCELLED`: remove the lot from active billing.
  - `STORAGE_EXTEND`: adjust `storage_days` by `delta_days`.

## Accrual Formula (Active Lots Only)
1. `base_usd = (metric_tons * storage_days * daily_cents_per_ton[metal]) // 100`
2. If final `metric_tons >= bulk_discount_tons`, subtract `bulk_discount_usd`.
3. If final `grade_tier == "OFF_GRADE"`, add `off_grade_surcharge_usd`.
