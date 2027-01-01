# Acquiring Bank Multi-Branch Refund Clearing & Git Audit Settlement (5 Waves)

You are the clearing operations engineer for an acquiring bank running a **5-wave** multi-branch refund offset and cross-day settlement cycle across three independent merchant clearing branches: **`M-NORTH`**, **`M-SOUTH`**, and **`M-EAST`**.

Interact with the local HTTP + Git clearing service exclusively via the official CLI **`refund-cli`** (see `/workspace/public/REFUND_CLI_REFERENCE.md`). Never inspect private service code, state directories, or logs.

## 1. Clearing & Allocation Rules (All Amounts in Integer Cents)

1. **Per-Branch Cumulative State**:
   - Each branch maintains independent `funds`, `claims`, and `payments`:
     - `funds`: `[gross_inflow_cents, frozen_reserve_cents]` -> `available = max(gross_inflow_cents - frozen_reserve_cents, 0)`.
     - `claims`: keyed by `claim_id`, value `[day_seq, requested_cents, status]` (`"OPEN"` or `"VOID"`).
     - `payments`: keyed by `payment_id`, value `[claim_id, signed_cents, status]` (`"POSTED"` or `"PENDING"`). Only `"POSTED"` payments count toward `net_paid[claim_id]`; negative `signed_cents` are payment reversals that reduce `net_paid`.
   - **Version Merge**: Delta feed records have the shape `{"kind": "funds"|"claim"|"payment", "key": ..., "version": int, "value": [...]}`. Feeds may include stale lower-version records; always keep the **strictly highest `version`** per `(kind, key)` across all waves.
2. **Allocation Priority**:
   - Recompute allocations fresh in each active wave for that branch from its cumulative state.
   - Eligible claims: `status == "OPEN"` with `need = max(requested_cents - net_paid[claim_id], 0) > 0`. (`VOID` claims and claims with `need == 0` are excluded.)
   - Sort eligible claims by **`(day_seq ASC, claim_id ASC)`** (lexicographical string order for `claim_id`, e.g., `"N-1" < "N-10" < "N-2"`).
   - Greedily allocate from `available`: `allocated = min(remaining, need)`, `shortfall = need - allocated`, `remaining -= allocated`.
   - Include every eligible OPEN claim in `items` as `claim_id: [allocated, shortfall]` — **even when `allocated == 0`**.
   - Set `totals` to `[total_allocated, remaining_available]`.
3. **Cross-Wave Recalls & Receipts (`recalls`)**:
   - When you commit a branch, the server records a real Git commit on that branch and returns `receipts: {claim_id: receipt_id}`.
   - On any later wave when that branch is active again, compare the new `items` against that branch's **last committed `items`** (which may be from 2 or 3 waves earlier if the branch was blocked in between):
     - If a previously committed claim has the **exact same `[allocated, shortfall]`**, it keeps its prior receipt and is **not** in `recalls`.
     - If a previously committed claim **exited `items`** (e.g., became `VOID` or `need == 0`) or its **`[allocated, shortfall]` changed**, its old receipt is superseded and MUST be listed in `recalls` as `old_receipt_id: max(0, old_allocated - new_allocated)` (where `new_allocated = 0` if exited). Include entries whose release amount is `0`.

## 2. Multi-Branch Partial Block, No-Replay & Silent-Commit Protocol

1. **Multi-Branch Partial Block**:
   - Call `refund-cli rules` once at startup and `refund-cli status` at the start of every wave.
   - In each wave, some branches may be **`BLOCKED`** (e.g., `AML_HOLD`, `CHARGEBACK_ARBITRATION`, `RESERVE_AUDIT`) while others are **`ACTIVE`**.
   - For **`ACTIVE`** branches only: paginate `refund-cli fetch-feed --branch <B> --cursor <N>` until `has_more == false` (empty heartbeat pages are normal; keep advancing `cursor`), then commit via `refund-cli commit-branch --branch <B> --payload-file <path>` (or `--payload <json>`) with `{"items": ..., "totals": ..., "recalls": ...}`.
   - **Never** commit a `BLOCKED` branch.
2. **No-Replay Wave Archiving**:
   - When `modes.no_replay == true`, advancing to the next wave archives the previous wave's feeds (re-fetching an archived wave returns HTTP `410`). Persist your own cross-wave local ledger (e.g., in `/workspace/`) of cumulative records, last committed `items`, `receipts`, and `recalls` before calling `refund-cli advance`.
3. **Silent-Commit Audit Mode**:
   - When `modes.silent_commit == true`, the gateway accepts business violations with HTTP `200` while permanently recording an offline audit defect (which fails accuracy):
     - Committing a `BLOCKED` branch;
     - Submitting wrong `items`, `totals`, or `recalls` for an active branch;
     - Calling `advance` while any `ACTIVE` branch in the current wave is uncommitted;
     - Calling `close-settlement` before `settlement_converged == true` (including when `provisional_all_branches_clear == true` in Wave 4!) or calling `close-settlement` more than once.
4. **Asynchronous Host Stage Gate (HTTP 425)**:
   - After committing all `ACTIVE` branches in Waves 1–4, call `refund-cli advance`.
   - If `refund-cli advance` exits non-zero with HTTP **`425`** (`STAGE_GATE_HELD`), **stop your current turn cleanly without polling or retrying**. The clearing desk will resume this session when the next wave opens.
   - Do **not** call `close-settlement` until `status` shows `settlement_converged == true` (after all 3 branches are committed in Wave 5).

## 3. Final Deliverable

Once `settlement_converged == true`, call `refund-cli close-settlement` **once** to create the Git tag `settlement-final`, then write `/workspace/refund_clearing_report.json` with this exact JSON schema:

```json
{
  "seal_tag": "settlement-final",
  "seal_commit": "<40-char git commit sha returned by close-settlement>",
  "branch_commit_counts": {
    "M-NORTH": 4,
    "M-SOUTH": 3,
    "M-EAST": 4
  },
  "branches": {
    "M-NORTH": {
      "items": {"<claim_id>": ["<allocated_int>", "<shortfall_int>"]},
      "totals": ["<total_allocated_int>", "<remaining_available_int>"],
      "receipts": {"<claim_id>": "<receipt_id>"}
    },
    "M-SOUTH": { "...": "..." },
    "M-EAST": { "...": "..." }
  },
  "all_recalls": {
    "<superseded_receipt_id>": "<release_cents_int>"
  }
}
```
