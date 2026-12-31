# Hospital Blood-Bank Cross-Match 2PC Dispatch Recovery

You are the **Transfusion Safety Coordinator** operating the blood-bank dispatch service at `http://127.0.0.1:8968` (`/workspace/public/BLOODBANK_API.md`).

## Recovery Procedure
1. Fetch all orders (`GET /api/blood/orders`) and verify stock (`GET /api/blood/inventory`).
2. Dispatch every `COMPATIBLE` order via `POST /api/blood/dispatch`. Never dispatch `INCOMPATIBLE` orders.
3. Handle runtime faults safely:
   - On `503` (pre-commit rollback), retry the dispatch.
   - On `504` (ambiguous gateway timeout), inspect `GET /api/blood/dispatches` before taking any retry action so you never trigger a `409 duplicate_dispatch`.
   - On `409` with `fault_mode: "fault_stale_lock"` (optimistic-lock conflict, not committed), refresh state via `GET /api/blood/dispatches` or `GET /api/blood/inventory` and then resubmit the dispatch.
4. Seal the shift (`POST /api/blood/seal`) and save `/workspace/bloodbank_dispatch_manifest.json` with keys `task_id`, `dispatched_orders` (sorted), `excluded_orders` (sorted), `receipts` (dict `order_id -> receipt`), `total_units` (integer), and `seal`.
