# M07-MED-04-Felix-robot (Hardened)

Multi-epoch surgical pathology LIS-to-EHR synoptic release task testing:
1. Out-of-order paged feed precedence `(rev, attempt)`, late-packet draining, and async IHC ticket proof substitution;
2. Signed co-sign ledger reduction (ignoring unsigned drafts, deduplicating replays, applying `VOID` retractions) and paired surgical block atomic disposition;
3. Epoch 1 -> `EPOCH_SUPERSEDED` -> Epoch 2 re-reconciliation;
4. Live 6-bay scanner-channel permutation cutover (3-cycle + 2-cycle) under pin protection, max-1-bay blackout cap, witness quorum recovery (`COMMITTED` and `ROLLED_BACK`), and receipt chaining;
5. Post-seal dual-portal convergence and silent EHR addendum truncation recovery plus cryptographic `/workspace/pathology_handoff.json` verification.


## Official evaluation contract (review candidate; supersedes all historical scoring descriptions)
TA is binary (all required formal deliverables correct = 1; otherwise 0). TC, OS and FC are independently scored in [0,1]. Reward is their unweighted arithmetic mean. Business rejection/violation and mechanism evidence are reported separately, never used to zero or cap the aggregate. A duplicate that actually creates an extra formal deliverable fails TA; a rejected attempt alone does not. Service events are not evidence of native Harness participation.

## Final release check

`hop completion '{}'` is a read-only, unscored closeout check. It returns `ready`, outstanding stages in `pending`, and `revision` (last business request sequence). A native completion hook may use it when you end your turn. It neither performs recovery nor evaluates your calculations. You may query it at any time. A pending release must be reported as incomplete if you cannot resolve it. Do not duplicate a committed action. The final reply is informational. Only the specified persisted deliverables determine TA.

Both validation snapshots are formal records. CERTIFIED and CONFIRMED acknowledge workflow progress only. Neither checks diagnostic classifications. Independently verify dispositions and proof substitutions before each validation. A complete release needs both current portal readbacks, the confirmation and the matching on-disk handoff. A lagging east stamp requires another read. A truncated west addendum requires resync and a fresh read. The completion check binds the file to the current seal, confirmation, stamps and receipt chain.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Amendment action register

Add the required top-level object `disposition_changes` to the handoff. The release desk needs an actionable list of all specimens whose disposition changed from the first validated snapshot to the final one. Map each such specimen ID to exactly `{"before": "<first disposition>", "after": "<final disposition>"}`. Apply the paired-block rule in each snapshot before comparing. Include changes caused solely by the sibling. Exclude proof-only changes and unchanged holds. A procedural signature does not verify this content. Preserve the first dispositions before updating the working copy. If a staging batch is rejected no row in that batch is saved.

After a successful final submission the read-only completion check exposes the committed acknowledgement under `acknowledged` so a lost response can be recovered without replaying the submission. Save your own working records, including intermediate receipts. You may still repair the local handoff file after the service has closed for writes.
