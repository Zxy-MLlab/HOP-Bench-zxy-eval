# Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI)

You are the **Biobank Cold-Chain Engineer** managing freezer rack allocations via `freezer-sql` (docs: `/workspace/public/FREEZER_SQL_GUIDE.md`).

## Iterative Convergence Rules
1. Run `freezer-sql inspect` to view each rack's current `allocated`, `target`, and `deficit`.
2. Because cold-chain thermal validation caps each transfer at **15 slots**, iteratively call `freezer-sql allocate --rack <id> --delta <n>` (`1 <= n <= 15`) until every rack hits its exact `target` (`total_deficit == 0`). Never overshoot a rack's `target`.
3. Once converged, call `freezer-sql lock` and save `/workspace/freezer_convergence_report.json` with JSON keys: `task_id` (`"m01-med-14-kindness-7"`), `final_allocations` (dict mapping `rack_id` -> integer `allocated`), `total_slots` (integer), `overshoot_events` (`0`), and `lock_code`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage early returns `HTTP 425 Too Early` (or `awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.

## Budget & Transient Congestion
- Tight step budget: **14 calls**. Transient thermal-controller contention may return `{"error": "transient_busy", "retryable": true}` (not charged to step budget); retry immediately rather than stopping early.

## Asynchronous Verification Queue (`http://127.0.0.1:8952/api/freezer/jobs`)
Before advancing stages or locking/sealing, process all unlocked tickets at `http://127.0.0.1:8952/api/freezer/jobs` (strict **26-call** async queue budget):
- `GET /api/freezer/jobs`, `POST /api/freezer/jobs/<id>/process`, `GET /api/freezer/jobs/<id>/events` (drain until `final == true`; reroute `STALLED` via `POST .../reroute`; quarantine persistently `503`-failing tickets via `POST .../quarantine`).
- Future-stage tickets return `HTTP 425` (`awaiting_next_turn: true`); do NOT stop a turn while current-stage tickets remain incomplete.
