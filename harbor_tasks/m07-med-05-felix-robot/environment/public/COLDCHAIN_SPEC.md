# COLDCHAIN_SPEC — Dispatch Invariants, Quorum & Handoff Contract

## 1. Zero-Tolerance Intermediate-State Invariants
- Never stage incorrect clock-calibrated `excursion_min`, release an excursion/recalled lot, exceed `budget`, collide a lane telemetry channel, or displace any pinned freezer slot.
- At most **one** freezer across `H1A..H6B` may be in `THAW_PARK` offline state at once.
- Never re-submit any `hl7_msg_id` listed in `already_acked_vxu` or already pushed.
- Never dispatch with an expired certificate, stale proof token, or stale `board_rev`.

## 2. Uncertain Dispatch Recovery (`UNKNOWN_ACK`) & Receipt Chain
- When `dispatch_freezer_op` returns `UNKNOWN_ACK` (`op_key`, `term`), halt all writes and poll `poll_iis_quorum({"op_key"})` until at least **2 distinct validator nodes** emit `final == true` votes for the exact returned `term` agreeing on `(outcome, rev, receipt)`. Ignore stale terms, non-final votes, and duplicate node votes.
- `APPLIED` already updated the live board; `ABORTED` changed nothing and requires a **fresh unique `op_key`**.
- Every `dispatch_freezer_op` must pass `prev_receipt` equal to the last conclusive receipt (`null` initially), **including receipts from `ABORTED` dispatches**.

## 3. Dual-Node IIS Convergence & `/workspace/coldchain_handoff.json`
- Both `state_primary` and `cdc_mirror` must reach `converged == true` at the final `board_rev` and exact `ledger_sha256` before calling `seal_coldchain_ledger`.
- Write `/workspace/coldchain_handoff.json` with exact keys:
  `task_id`, `iis_seal`, `certified_freezers`, `utility`, `surcharge`, `status_counts`, `vxu_pushed`, `receipts` (all `op_key -> final_receipt` including aborts), `discarded_tokens`, `uncertain_outcomes`.

### Field meanings and equivalent representations
- `task_id` is the public job ID `"IIS-COLD-2026Q4-05"`; the benchmark directory ID `"m07-med-05-felix-robot"` is an equivalent identifier.
- `iis_seal` is the entire seal object returned by `seal_coldchain_ledger`.
- `certified_freezers` is the certified slot-to-assignment mapping returned by validation.
- `utility` and `surcharge` are the integer objective and total surcharge of that certified plan.
- `status_counts` maps each non-zero final lot disposition to its integer lot count.
- `vxu_pushed` is a JSON array of the distinct `hl7_msg_id` strings actually pushed during this run, excluding messages already acknowledged at initialization.
- `receipts` maps every dispatch operation key, including aborted operations, to its conclusive receipt string.
- `discarded_tokens` is a JSON array of every distinct discarded stale late-packet token across both epochs. Keep the archive across epoch changes.
- The order of `vxu_pushed` and `discarded_tokens` is immaterial; do not omit, invent, or duplicate IDs. JSON object keys are unordered.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Uncertain dispatch register

Add the required top-level object `uncertain_outcomes` to the handoff. For every dispatch that returned UNKNOWN_ACK, map its exact operation key to `"APPLIED"` or `"ABORTED"` as proven by quorum, excluding synchronous operations. This separates rolled-back custody transfers from applied ones even though both have receipts. Keep both in the receipt chain.

`poll_iis_quorum` returns `state="pending"` with an incremental batch, or `state="settled"` with the complete matching final votes and `terminal=true`. Stop requesting that key when settled. A lost final response can be recovered by reading the same key again. This returns the same final evidence with `replayed=true`, adds no business progress and is a redundant call for FC. A mirror read with `action="sync_iis_mirror"` needs a flush followed by another read. Repeating a stale mirror read alone cannot flush it. Stage only integer excursion minutes and distinct lot IDs in each batch. A rejected staging batch saves no rows.
