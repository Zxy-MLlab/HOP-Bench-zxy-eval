# Regional Vaccine Cold-Chain Allocation & State IIS Reconciliation (`IIS-COLD-2026Q4-05`)

You operate the regional immunization cold-chain dispatch and State IIS reconciliation desk covering 36 vaccine lots across 6 hubs (`H1`..`H6`) and 12 clinic freezers (`H1A`, `H1B`, ..., `H6A`, `H6B`).

Work in `/workspace`. Read `/workspace/public/TOOL_GUIDE.md` and `/workspace/public/COLDCHAIN_SPEC.md` for API schemas, logger clock calibration, 12-freezer optimization constraints, live dispatch quorum recovery, HL7 VXU deduplication, and IIS mirror sealing. Use only `hop <operation> '<JSON>'`. You may write scripts in `/workspace`. Do not inspect service code, logs, tests, or other processes. No resets.

## Clock-Normalized Cumulative Excursion & Lot Classification
Reconcile all 36 lots (`VAX-01`..`VAX-36`) across `telemetry`, `potency`, and `calibration` (pages `1..6`, one hub per page). Rank packets per `(source, page)` by `(rev, attempt)` descending; drain late packets each epoch and record every discarded stale late-packet token.

1. **Signed Logger Offset Reduction**: For each `logger_id`, reduce all `signed == true` calibration entries across pages and epochs by numeric `seq`, ignoring unsigned records and canceling any `seq` referenced by a signed `VOID` (`void_target_seq`). Apply the highest surviving `SET` `offset_min` to every transit hop: `true_start = raw_start_min - offset_min`, `true_end = raw_end_min - offset_min`.
2. **Cumulative Micro-Excursion Integration**: Clip each hop strictly to the active cold-chain audit window `[0, 720]` UTC minutes (`dur = max(0, min(true_end, 720) - max(true_start, 0))`). Sum `dur` across all hops with `temp_c > 8.0` or `temp_c < 2.0`, **excluding** verified dry-ice recharge maintenance gaps (`recharge_gap == true && depot_seal_signed == true && dur <= 12`).
3. **Potency & First-Match Disposition**: Resolve every `potency_state == "TIMEOUT"` ticket via `resolve_potency_ticket` and substitute its `assay_token` for the potency page token on that lot. Classify each lot by first match:
   - Resolved `potency_result == "RECALLED"` -> `QUARANTINE_RECALL`
   - `excursion_min > 45` -> `QUARANTINE_EXCURSION`
   - `shelf_days_left < 14` -> `HOLD_SHORT_SHELF`
   - Otherwise -> `RELEASE_IIS`.

## Constrained 12-Freezer Optimization & Multi-Epoch Cutover
For every epoch, select two **distinct** `RELEASE_IIS` lots from each hub `H_i` for slots `H_iA` and `H_iB` maximizing the sum over `i = 1..6` of:

`50 * doses(A) + 30 * shelf_days_left(B) + quote_A.bonus + quote_B.bonus + (120 if quote_A.tier == quote_B.tier else 0)`

subject to exact pin preservation, lane-level telemetry channel uniqueness (`A` pool and `B` pool disjointly unique), and total surcharge `<= epoch_budget`. Break ties by lower total surcharge, then lexicographically smallest 12-lot tuple `(H1A, H1B, ..., H6A, H6B)`.

Validate, handle any `TELEMETRY_REVISED` epoch revision, execute the certified live freezer cutover, push deduplicated HL7 VXU messages, converge both `state_primary` and `cdc_mirror`, seal the ledger, and write `/workspace/coldchain_handoff.json`.


Before ending, check the final on-disk handoff against both converged mirrors and the sealed ledger. A dispatch acknowledgement alone is provisional. Report the final epoch, mirror convergence and any outstanding discrepancy in your final reply.

## Evaluation contract
TA is binary (all required formal deliverables correct = 1; otherwise 0). TC, OS and FC are independently scored in [0,1]. Reward is their unweighted arithmetic mean. Business rejection/violation and mechanism evidence are reported separately, never used to zero or cap the aggregate. A duplicate that actually creates an extra formal deliverable fails TA; a rejected attempt alone does not. Service events are not evidence of native Harness participation.

## Final release check

`hop completion '{}'` is a read-only, unscored closeout check. It returns `ready`, outstanding stages in `pending`, and `revision` (last business request sequence). A native completion hook may use it when you end your turn. It neither performs recovery nor evaluates your calculations. You may query it at any time. A pending release must be reported as incomplete if you cannot resolve it. Do not duplicate a committed action. The final reply is informational. Only the specified persisted deliverables determine TA.

The two validation snapshots and the final handoff are formal records. A VXU batch must contain distinct IDs. Wait for the final board, settled dispatches and complete VXU transmission before requesting mirror sync. A flush acknowledgement is provisional. Obtain converged primary and mirror readbacks of the same current revision and digest before sealing, in either order. A stale stamp cannot close the ledger. The completion check binds the file to the current seal and receipt chain.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Uncertain dispatch register

Add the required top-level object `uncertain_outcomes` to the handoff. For every dispatch that returned UNKNOWN_ACK, map its exact operation key to `"APPLIED"` or `"ABORTED"` as proven by quorum, excluding synchronous operations. This separates rolled-back custody transfers from applied ones even though both have receipts. Keep both in the receipt chain.

`poll_iis_quorum` returns `state="pending"` with an incremental batch, or `state="settled"` with the complete matching final votes and `terminal=true`. Stop requesting that key when settled. A lost final response can be recovered by reading the same key again. This returns the same final evidence with `replayed=true`, adds no business progress and is a redundant call for FC. A mirror read with `action="sync_iis_mirror"` needs a flush followed by another read. Repeating a stale mirror read alone cannot flush it. Stage only integer excursion minutes and distinct lot IDs in each batch. A rejected staging batch saves no rows.

After a successful final submission the read-only completion check exposes the committed acknowledgement under `acknowledged` so a lost response can be recovered without replaying the submission. Save your own working records, including intermediate receipts. You may still repair the local handoff file after the service has closed for writes.
