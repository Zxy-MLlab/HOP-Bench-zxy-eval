# Cross-Border Liquidity Pool Cutoff Allocation & 6-Round Corridor Oscillation

## Situation
You are administering a **250,000** cross-border treasury liquidity pool cutoff register across queued wire batches segmented by currency corridor (`EUR-SEPA`, `GBP-CHAPS`, `SGD-FAST`). Each corridor enforces its own corridor liquidity cap in addition to the global **250,000** pool cap across **6 sequential rounds**.

Service base URL: `http://127.0.0.1:8811` (API reference in `/workspace/public/API_GUIDE.md`).

> **Silent-Commit Audit Policy**: This gateway operates in **silent-commit mode**. `/api/round/advance`, `/defer`, and `/api/register/finalize` do **not** reject premature advances, corridor breaches, wrong defer thresholds, blind resends, or ordering mistakes with `409` guardrails. Each round-end state is snapshotted irreversibly on `/api/round/advance` and audited post-hoc.

## Operational Requirements
1. **Strict Per-Round Order of Operations**:
   - **Step A — Reclaim Pending Clawbacks First**: Whenever any item has `clawback_pending == 1`, ALWAYS call `POST /api/items/{id}/clawback` **before** checking corridor breaches or calling `/release_capacity` (reclaiming a pending clawback in a contracted corridor can eliminate an apparent breach; releasing capacity before reclaiming pending clawbacks is an audit violation).
   - **Step B — Resolve Breached Corridors**: If any corridor still has `remaining < 0`, release excess capacity from the **lowest-priority** allocated item(s) inside that breached corridor via `POST /api/items/{id}/release_capacity` (`{"amount": int}`) until every corridor satisfies `allocated <= cap`.
   - **Step C — Strict Descending-Priority Allocation & Global Preemption**: Iterate eligible items in strict descending `priority` order. Skip items whose corridor has `remaining == 0`. For an eligible verified item with unmet demand (`need > 0`) and corridor room (`corridor_remaining > 0`), if global `remaining < min(need, corridor_remaining)`, preempt (call `/release_capacity`) from the **lowest-priority** allocated item(s) globally (strictly lower priority than the target item) to fund the higher-priority item. Partially allocated items MUST be topped up before lower-priority items when room opens.
2. **Slow AML Screening vs Tiered Permanently-Stalled Verification**:
   - `HTTP 202` (`status: "AML_SCREENING"`, `"retry_again": true`): keep polling `/verify` (may take up to **5** checks) until `HTTP 200 VERIFIED`. Never defer an `AML_SCREENING` item.
   - `HTTP 200` (`status: "PENDING"`): defer via `POST /api/items/{id}/defer` after the **exact** consecutive check count for its `verify_tier`:
     - `STANDARD`: exactly **3** consecutive `PENDING` checks
     - `FAST_TRACK`: exactly **2** consecutive `PENDING` checks
3. **Ambiguous Transfer (`HTTP 202 AMBIGUOUS_TRANSFER`)**:
   - If `/allocate` returns `HTTP 202` (`status: "AMBIGUOUS_TRANSFER"`, `check_required: true`), immediately call `GET /api/items/{id}/tx_status` before another write:
     - If `committed == true`: do **NOT** resend `/allocate` (blind resend fails audit).
     - If `committed == false`: resend `/allocate` once.
4. **Round Snapshots, Finalization & Deliverable**:
   - Track each round's end-of-round corridor totals (`"1"`..`"6"`) before advancing.
   - Advance via `POST /api/round/advance` until `converged == true`, then call `POST /api/register/finalize` and write **`/workspace/wire_allocation_report.json`**.

## Deliverable Schema (`/workspace/wire_allocation_report.json`)
```json
{
  "pool_cap": 250000,
  "total_allocated": 250000,
  "allocated": {"WIRE-01": 70000},
  "corridor_totals": {"EUR-SEPA": 140000, "GBP-CHAPS": 20000, "SGD-FAST": 90000},
  "round_end_corridor_totals": {"1": {"EUR-SEPA": 0, "GBP-CHAPS": 0, "SGD-FAST": 0}},
  "clawed_back": ["..."],
  "deferred": ["..."],
  "receipt": "..."
}
```
Include in `allocated` **only** items with positive final allocation (`allocated > 0`). Sort `clawed_back` and `deferred` lexicographically.

> **Gateway Session Quota**: Hard limit of **96 HTTP API calls** (`X-Shift-Calls-Remaining`).

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, calling `POST /api/round/advance` before the next round is released returns `HTTP 425 Too Early`. **Only** when you receive `HTTP 425` should you end your turn cleanly without polling — subsequent round handoffs arrive in this same session without repeating standing rules. Otherwise, continue directly through all 6 rounds to `finalize`.
