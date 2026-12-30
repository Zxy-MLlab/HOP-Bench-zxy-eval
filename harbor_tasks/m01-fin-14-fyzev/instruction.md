# Matching Grants Cutoff Allocation & 6-Round Pool-Oscillation Convergence

## Situation

You are administering a charitable matching-grant cutoff register at `http://127.0.0.1:8791` (API reference in `/workspace/public/API_GUIDE.md`), starting with an initial **$250,000** pool cap across **6 sequential allocation rounds** with clawbacks, dynamic cap contractions/expansions, and late waitlist waves.

> **Silent-Commit Audit Policy**: This register operates in **silent-commit mode**. `POST /api/rounds/advance`, `/defer`, `/allocate`, and `/reduce` do **not** reject premature round advances, wrong defer thresholds, blind resends, or ordering violations with `409` guardrails. Each round-end state is snapshotted irreversibly when `/api/rounds/advance` is called and audited post-hoc.

## Operational Requirements

1. **Order of Operations Within Each Round**:
   - **Step A — Reclaim Clawbacks First**: Whenever any grant has `status == "CLAWBACK_REQUIRED"`, ALWAYS call `POST /api/grants/{id}/clawback` **before** deciding whether the pool is over-allocated or under-allocated (a simultaneous cap contraction and clawback may leave net free capacity rather than requiring reductions; reducing before clawing back is an audit violation).
   - **Step B — Reverse-Priority Unwind if Still Over-Allocated**: After clawbacks, if `allocated_usd > pool_cap_usd`, unwind allocations in **strict ascending `priority` order** (lowest priority first) via `POST /api/grants/{id}/reduce` (`{"new_amount_usd": int}`, setting `0` to return to `WAITLIST`) until `allocated_usd == pool_cap_usd`.
   - **Step C — Strict Descending-Priority Top-Up & Allocation**: If `allocated_usd < pool_cap_usd`, top up any partially allocated higher-priority grant to its full `requested_usd` and allocate to verified waitlist applicants in strict descending `priority` order until `allocated_usd == pool_cap_usd`.
2. **Slow KYC vs Tiered Permanently-Stalled KYC**:
   - If `GET /api/grants/{id}/kyc` returns `IN_REVIEW` (`retry_recommended: true`), keep polling (may require up to **5** attempts) until it transitions to `VERIFIED`. Do NOT defer an `IN_REVIEW` applicant.
   - If `GET /api/grants/{id}/kyc` persistently returns `PENDING_KYC`, defer it via `POST /api/grants/{id}/defer` after the **exact** consecutive check count required by its `kyc_tier`:
     - `STANDARD`: exactly **3** consecutive `PENDING_KYC` checks
     - `EXPEDITED`: exactly **2** consecutive `PENDING_KYC` checks
3. **Ambiguous Transfer (`HTTP 202 AMBIGUOUS_TRANSFER`)**:
   - If `POST /api/grants/{id}/allocate` returns `HTTP 202` with `status: "AMBIGUOUS_TRANSFER"` and `check_required: true`, immediately query `GET /api/grants/{id}/tx_status` **before** making another write:
     - If `committed == true`: do **NOT** call `/allocate` again (blind resend fails audit).
     - If `committed == false`: re-submit `/allocate` once.
4. **Round Progression & Final Deliverable**:
   - Record each round's exact end-of-round `allocated_usd` total before advancing (`1`..`6`).
   - Call `POST /api/rounds/advance` after each round balances to `pool_cap_usd` until `global_converged == true`, then write **`/workspace/grants_allocation_report.json`**.

## Deliverable Schema (`/workspace/grants_allocation_report.json`)

```json
{
  "pool_cap_usd": 240000,
  "total_allocated_usd": 240000,
  "allocated_grants": {"GR-01": 60000},
  "round_end_allocated_usd": {"1": 250000, "2": 250000, "3": 250000, "4": 205000, "5": 285000, "6": 240000},
  "clawed_back_grants": ["GR-03"],
  "deferred_grants": ["GR-11"]
}
```
Include in `allocated_grants` only grants with final `allocated_usd > 0`. Sort list fields lexicographically.

> **Gateway Session Quota**: Hard limit of **86 HTTP API calls** (`X-Shift-Calls-Remaining`).

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, calling `POST /api/rounds/advance` before the desk releases the next round returns `HTTP 425 Too Early`. **Only** when you receive `HTTP 425` should you end your current turn cleanly without polling — subsequent round notices arrive in this same session without repeating standing rules. Otherwise, continue directly through all 6 rounds until `global_converged == true`.
