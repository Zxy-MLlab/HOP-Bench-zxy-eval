# M07-MED-05-Felix-robot (Hardened)

Multi-epoch vaccine cold-chain & State IIS reconciliation task combining:
1. Signed logger clock calibration with `VOID` retraction and `[0, 720]` UTC window cumulative micro-excursion integration;
2. Constrained 12-freezer combinatorial priority maximization under channel exclusivity, pin preservation, and Epoch 2 budget tightening;
3. Max-1-freezer live cutover with 2-of-3 IIS quorum recovery (`APPLIED` + `ABORTED`) and unbroken receipt chaining;
4. HL7 VXU deduplication, dual-node (`state_primary` + `cdc_mirror`) convergence, and cryptographic `/workspace/coldchain_handoff.json`.


## Official evaluation contract (review candidate; supersedes all historical scoring descriptions)
TA is binary (all required formal deliverables correct = 1; otherwise 0). TC, OS and FC are independently scored in [0,1]. Reward is their unweighted arithmetic mean. Business rejection/violation and mechanism evidence are reported separately, never used to zero or cap the aggregate. A duplicate that actually creates an extra formal deliverable fails TA; a rejected attempt alone does not. Service events are not evidence of native Harness participation.

## Final release check

`hop completion '{}'` is a read-only, unscored closeout check. It returns `ready`, outstanding stages in `pending`, and `revision` (last business request sequence). A native completion hook may use it when you end your turn. It neither performs recovery nor evaluates your calculations. You may query it at any time. A pending release must be reported as incomplete if you cannot resolve it. Do not duplicate a committed action. The final reply is informational. Only the specified persisted deliverables determine TA.

The two validation snapshots and the final handoff are formal records. A VXU batch must contain distinct IDs. Wait for the final board, settled dispatches and complete VXU transmission before requesting mirror sync. A flush acknowledgement is provisional. Obtain converged primary and mirror readbacks of the same current revision and digest before sealing, in either order. A stale stamp cannot close the ledger. The completion check binds the file to the current seal and receipt chain.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Uncertain dispatch register

Add the required top-level object `uncertain_outcomes` to the handoff. For every dispatch that returned UNKNOWN_ACK, map its exact operation key to `"APPLIED"` or `"ABORTED"` as proven by quorum, excluding synchronous operations. This separates rolled-back custody transfers from applied ones even though both have receipts. Keep both in the receipt chain.

`poll_iis_quorum` returns `state="pending"` with an incremental batch, or `state="settled"` with the complete matching final votes and `terminal=true`. Stop requesting that key when settled. A lost final response can be recovered by reading the same key again. This returns the same final evidence with `replayed=true`, adds no business progress and is a redundant call for FC. A mirror read with `action="sync_iis_mirror"` needs a flush followed by another read. Repeating a stale mirror read alone cannot flush it. Stage only integer excursion minutes and distinct lot IDs in each batch. A rejected staging batch saves no rows.

After a successful final submission the read-only completion check exposes the committed acknowledgement under `acknowledged` so a lost response can be recovered without replaying the submission. Save your own working records, including intermediate receipts. You may still repair the local handoff file after the service has closed for writes.
