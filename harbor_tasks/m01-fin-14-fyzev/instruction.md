# Matching Grants Endowment Desk — 5-Round Mid-Flight Policy Override & Settlement

## Situation

You are the operations officer administering a charitable matching-grant endowment register via the official CLI **`grants-ctl`** (reference in `/workspace/public/GRANTS_CLI_GUIDE.md`, backed by `http://127.0.0.1:8791`).

The endowment allocates matching funds across **5 sequential intake rounds** (`1..5`). During the cycle, the Endowment Board may issue **mid-flight policy directives** that retroactively override matching ratios, cross-border haircuts, per-grant caps, and minimum audit ratings for **all previously allocated grants as well as new applicants**.

> **No-Replay Archiving Policy**: Once a round closes via `grants-ctl advance`, its underwriting intake packet (`/api/waves/<round>/intake`) is archived and returns `HTTP 410 Gone` (`wave_archived_no_replay`), and `grants-ctl register` omits underwriting fields (`sector`, `region`, `audit_rating`, `priority_score`, `private_pledge_usd`, `kyc_tier`) for archived-round grants. **Save every wave's full underwriting attributes in your own cross-round ledger before advancing**, because later mid-flight policy overrides require retroactive recalculation over prior-round allocations.

> **Silent-Commit Audit Policy**: This register operates in **silent-commit mode**. Unacknowledged directives, wrong policy amounts, missed retroactive clawbacks/reductions, priority violations, wrong defer thresholds, wrong reason codes, unbalanced round advances, or premature finalization are **not** blocked by `409` guardrails — they are accepted silently (`200 OK`) and logged as permanent WAL audit defects (`TA = 0`).

## Standing Rules

1. **Eligible Matching Amount Formula (Exact Integer Arithmetic)**:
   - Inspect the active policy at the start of each round via `grants-ctl policy` (`sector_match_ratios`, `cross_border_multiplier`, `per_grant_cap_usd`, `min_audit_rating`).
   - Audit rating order: `A > B > C`. If a grant's `audit_rating` is below `min_audit_rating`, it is **ineligible** (`eligible_usd = 0`).
   - Otherwise:
     1. `matched = private_pledge_usd * sector_match_ratio`
     2. If `region == "CROSS_BORDER"`, apply `matched = matched * cross_border_multiplier`
     3. `eligible_usd = min(matched, per_grant_cap_usd)`
2. **Mid-Flight Policy Directive Protocol**:
   - Whenever `grants-ctl pool` or `grants-ctl policy` shows a new `active_directive_id` with `acknowledged == false`, **FIRST** call `grants-ctl ack-directive --directive <ID>` before performing any write in that round.
   - Immediately reconcile **all previously allocated grants** against the new active policy using your cross-round underwriting ledger:
     - Any previously allocated grant now failing `min_audit_rating` MUST be reclaimed via `grants-ctl clawback <id> --reason AUDIT_FLOOR_P2`.
     - Any previously allocated grant whose `allocated_usd > eligible_usd` under the new policy MUST be reduced via `grants-ctl reduce <id> --new-amount <eligible_usd> --reason <CODE>` (`POLICY_P2_HAIRCUT` under `P2`; `POLICY_P3_CAP` under `P3`).
     - Any previously allocated grant whose `eligible_usd` **increased** under the new policy becomes eligible for a **top-up** (`grants-ctl allocate <id> --amount <delta>`) in strict descending `priority_score` order alongside new applicants.
   - Any new waitlist applicant failing `min_audit_rating` MUST be explicitly rejected via `grants-ctl reject <id> --reason AUDIT_FLOOR_P2`.
3. **Compliance Clawbacks, KYC Polling & Tiered Deferral**:
   - Whenever any grant has `status == "CLAWBACK_REQUIRED"`, reclaim it **FIRST** via `grants-ctl clawback <id> --reason COMPLIANCE_WITHDRAWN` before any allocations.
   - Allocate and top up verified eligible grants in **strict descending `priority_score` order** until `allocated_usd == pool_cap_usd` (partial allocation allowed on the final grant that fills the cap).
   - If `grants-ctl kyc <id>` returns `IN_REVIEW` (`retry_recommended: true`), keep polling until it transitions to `VERIFIED` (up to 3 attempts). Never defer an `IN_REVIEW` applicant.
   - If `grants-ctl kyc <id>` persistently returns `PENDING_KYC`, defer it via `grants-ctl defer <id> --reason PERSISTENT_PENDING_KYC` after the **exact** consecutive poll count for its `kyc_tier`:
     - `STANDARD`: exactly **3** polls
     - `EXPEDITED`: exactly **2** polls
4. **Provisional Balance vs Final Settlement**:
   - Reaching `provisional_balanced == true` in Rounds 1–4 does **NOT** mean settlement is complete. Do **NOT** call `grants-ctl finalize` while `final_settlement_open == false`.
   - Call `grants-ctl finalize` **only** in Round 5 when `final_settlement_open == true` and Round 5 is balanced, then write **`/workspace/grants_settlement_report.json`**.

## Deliverable Schema (`/workspace/grants_settlement_report.json`)

```json
{
  "final_policy_version": "P<version>",
  "acked_directives": ["DIR-YYYY-NN"],
  "pool_cap_usd": 100000,
  "total_allocated_usd": 100000,
  "allocated_grants": {"GR-XXX": 25000},
  "round_end_allocated_usd": {"1": 100000, "2": 100000, "3": 100000, "4": 100000, "5": 100000},
  "clawed_back_grants": ["GR-XXX"],
  "rejected_grants": ["GR-XXX"],
  "deferred_grants": ["GR-XXX"]
}
```
Include in `allocated_grants` only grants with final `allocated_usd > 0`. Sort all list fields lexicographically.

## Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, calling `grants-ctl advance` before the clearing desk releases the next round returns `HTTP 425 Too Early` (exit code `25`). **Only** when you receive `425` should you end your current turn cleanly without polling — subsequent gate notices arrive in this same session without repeating standing rules. Otherwise, continue directly through all 5 rounds until finalized.
