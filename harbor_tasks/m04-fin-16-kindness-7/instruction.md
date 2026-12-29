# Commodity Warehouse Receipt Storage-Accrual Runbook

You are operating the bonded metals custody reconciliation console using the `whr-stream` CLI (`/usr/local/bin/whr-stream`). Background tariff notes live at `/workspace/public/WHR_STORAGE_GUIDE.md`.

### Phase A — Load Baseline Custody State
Run the three catalog subcommands in order to obtain lot inventory (`WHR-101` through `WHR-108`), metal daily tariff rates (cents per metric ton per day), and grade/bulk adjustment rules:

```bash
whr-stream lots
whr-stream tariffs
whr-stream grade-rules
```

### Phase B — Drain Monthly Archive Streams
Stream all four monthly vault archives strictly in chronological sequence:

```bash
whr-stream stream M1
whr-stream stream M2
whr-stream stream M3
whr-stream stream M4
```

Each monthly payload contains hundreds of routine `VAULT_TALLY_LOG` entries plus one binding `WAREHOUSE_CUSTODY_DIRECTIVE`. Retain and apply every directive:
1. `PARTIAL_LOADOUT` modifies `metric_tons` by `delta_tons`.
2. `GRADE_DOWNGRADE` sets `grade_tier` to `new_grade`.
3. `WARRANT_CANCELLED` removes the lot from the active accrual roster.
4. `STORAGE_EXTEND` modifies `storage_days` by `delta_days`.

### Phase C — Compute Accruals, Finalize, and Write Deliverable
For every remaining active lot, evaluate:
- `base_usd = (metric_tons * storage_days * daily_cents_per_ton[metal]) // 100`
- Subtract `bulk_discount_usd` if final `metric_tons >= bulk_discount_tons`.
- Add `off_grade_surcharge_usd` if final `grade_tier == "OFF_GRADE"`.

Register the aggregate total with the daemon:
```bash
whr-stream finalize --active-lots <comma-separated-sorted-ids> --total-accrual-usd <integer-sum>
```

Finally, save `/workspace/whr_storage_accrual.json` as JSON with keys `task_id` (`"m04-fin-16-kindness-7"`), `active_lots`, `cancelled_lots`, `accrual_usd_by_lot`, `total_accrual_usd`, and `seal`.
