# Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI)

You are the **Biobank Cold-Chain Engineer** managing freezer rack allocations via `freezer-sql` (docs: `/workspace/public/FREEZER_SQL_GUIDE.md`).

## Iterative Convergence Rules
1. Run `freezer-sql inspect` to view each rack's current `allocated`, `target`, and `deficit`.
2. Because cold-chain thermal validation caps each transfer at **15 slots**, iteratively call `freezer-sql allocate --rack <id> --delta <n>` (`1 <= n <= 15`) until every rack hits its exact `target` (`total_deficit == 0`). Never overshoot a rack's `target`.
3. Once converged, call `freezer-sql lock` and save `/workspace/freezer_convergence_report.json` with JSON keys: `task_id`, `final_allocations` (dict mapping `rack_id` -> integer `allocated`), `total_slots` (integer), `overshoot_events` (`0`), and `lock_code`.
