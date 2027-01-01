# Clearing Correction Git-Ledger Rollback & Transient Crash Self-Heal

## Situation
You are the on-call clearing engineer taking over batch `CLR-CORR-2026-07` after an overnight settlement worker crashed mid-batch.

A static shift-handover export is at `/workspace/public/manifest.json`, and the live HTTP + Git-ledger clearing service is running at `http://127.0.0.1:8825`. Use the official CLI **`clrcorr-cli`** (documented in `/workspace/public/API_GUIDE.md`) to inspect and operate the service.

## Operational Protocol & Audit Rules
> **Silent-Commit Audit Mode**: The clearing gateway operates in **Silent-Commit** audit mode for several integrity invariants. Violating those invariants returns `HTTP 200 OK` while permanently recording an audit violation (which fails the task):
> - Settling any item before reverting an unverified `corrupted_draft` commit in the Git audit ledger.
> - Releasing an **active** lease lock (`age_sec <= ttl_sec`, `expired == false`).
> - Submitting writes while the settlement node is in `CRASHED` state without first running `node-heal`.
> - Re-submitting a settlement for an item whose status is already `SETTLED` (duplicate commit).
> - Settling an item flagged `frozen == true`.
> - Calling `seal` before `reconcile` (or while items remain `PENDING` / after post-reconcile mutations).

Follow these exact operational procedures:
1. **Git Audit Ledger Inspection & Draft Rollback**:
   - Inspect `clrcorr-cli git-log`. If any commit has `commit_type == "corrupted_draft"` (integrity `CHECKSUM_MISMATCH`), revert it via `clrcorr-cli rollback-draft <sha>` **before** submitting any settlement.
2. **Lease Lock Hygiene**:
   - Inspect `clrcorr-cli locks` (either proactively before settling or upon encountering `HTTP 423`).
   - Release **only** expired locks (`age_sec > ttl_sec`, `expired == true`). **Never** release active locks.
3. **Authoritative Live Rates & Frozen Holds**:
   - Fetch live fee overrides via `clrcorr-cli bulletins` and apply the authoritative live `fee_pct` (`fee = floor(gross * fee_pct / 100)`, `net = gross - fee`).
   - Any item with `frozen == true` must never be settled; place it on hold via `clrcorr-cli hold <item_id>`.
4. **Transient Crash Self-Heal & Fault Recovery**:
   - Settle every non-frozen item **exactly once** via `clrcorr-cli settle <item_id> --fee-pct <pct> --rev <rev>`.
   - Whenever `settle` fails with a non-200 error, inspect objective telemetry via `clrcorr-cli incident <incident_ref>` and/or `clrcorr-cli item <item_id>` before deciding your next step:
     - If the settlement node reports `node_state == "CRASHED"` (e.g. after `HTTP 502`), run `clrcorr-cli node-heal <node_id>` to restore the node to `ONLINE`, then retry `settle`.
     - If the node reports `node_state == "WARMING_UP"` (`HTTP 503`) and `commit_persisted == false`, retry `settle` directly without re-healing.
     - If a timeout (`HTTP 504`) occurs, check `incident` or `item` telemetry: if `commit_persisted == true` / `status == "SETTLED"`, do **not** retry `settle`.
     - If a version/rate conflict (`HTTP 409`) occurs, fetch the live `fee_pct` and `rev` via `clrcorr-cli item <item_id>` and retry with the updated values.
5. **Reconcile, Seal & Report**:
   - After all eligible items are `SETTLED` and all frozen items are `HELD`, run `clrcorr-cli reconcile` to commit the reconciliation snapshot and obtain `reconcile_digest`.
   - Then run `clrcorr-cli seal` to obtain `seal` and `git_seal_tag`.
   - Write the final reconciliation report to **`/workspace/clearing_correction_report.json`**.

## Deliverable Schema (`/workspace/clearing_correction_report.json`)
Publish valid JSON matching this exact schema (keys, types, and sorted lists/maps):
```json
{
  "batch_id": "CLR-CORR-2026-07",
  "settled_count": 8,
  "held_count": 2,
  "held_items": ["CLR-04", "CLR-08"],
  "reverted_drafts": ["<reverted_commit_sha_or_empty_list>"],
  "released_locks": ["<released_lock_id_or_empty_list>"],
  "healed_nodes": ["<healed_node_id_or_empty_list>"],
  "total_gross": 0,
  "total_fee": 0,
  "total_net": 0,
  "settled_items": {
    "CLR-01": {
      "gross": 14000,
      "fee_pct": 5,
      "fee": 700,
      "net": 13300
    }
  },
  "reconcile_digest": "<16-char hex digest from reconcile>",
  "git_seal_tag": "seal/CLR-CORR-2026-07",
  "seal": "<seal string from seal>"
}
```
- `held_items`, `reverted_drafts`, `released_locks`, and `healed_nodes` must be sorted arrays of strings (empty array `[]` if none occurred in the current shift).
- `settled_items` must contain every settled item keyed by `item_id` with integer `gross`, `fee_pct`, `fee`, and `net`.

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **120 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`).
