# TOOL_GUIDE — Surgical Pathology LIS/EHR Gateway (`hop`)

Invoke tools with `hop <operation> '<JSON>'`. Input parameters are in `/workspace/public/input/pathology_batch_manifest.json`.

## Feed & Staging Operations
- `pull_lis_feed({"source": "grossing"|"synoptic"|"cosign", "page": 1..6})`: Returns `{epoch, source, page, packets}`. A page response may contain multiple packets with differing `(rev, attempt)`.
- `drain_late_amendments({})`: Drains queued late/out-of-order packets for the active epoch. Any late packet strictly older than the winning `(rev, attempt)` for its `(source, page)` is discarded; preserve all discarded late-packet tokens across all epochs.
- `resolve_ihc_ticket({"ticket": "<id>"})`: Resolves an asynchronous IHC molecular marker `TIMEOUT` and returns `{ticket, specimen_id, ihc_result, proof_token}`. Use `proof_token` in place of the synoptic page token for that specimen.
- `stage_pathology_rows({"rows": [...]})`: Upserts 1..12 specimen rows into the persistent draft. Exact row schema:
  `{"specimen_id": "SPEC-01", "disposition": "RELEASE_EHR", "proof": {"grossing": "<tok>", "synoptic": "<tok>", "cosign": "<tok>"}}`.
  Rows persist across epochs; restage every row whose disposition or proof token changes.
- `validate_release_manifest({})`: Commits a validation snapshot of all 36 staged rows. Returns either `EPOCH_SUPERSEDED` (with `next_epoch`, `changed_pages`, and an immediately expired certificate) or `CERTIFIED` (with active `certificate`, `target_bays`, and `manifest_sha256`).

## Cutover, Witness & Portal Operations
- `get_live_bays({})`: Returns live `board_rev`, `last_receipt`, `pinned_bays`, and current `bays` (`{slot: {specimen_id, channel} | null}`).
- `slot_cutover({"certificate", "board_rev", "op_key", "slot", "mode", "prev_receipt", ...})`:
  - `mode="PARK"` takes `slot` offline and releases its scanner channel.
  - `mode="BIND"` assigns certified `specimen_id` and `channel` to `slot`.
  - Returns either synchronous `COMMITTED` (`board_rev`, `receipt`) or `STATUS_UNCERTAIN` (`op_key`, `term`).
- `poll_cutover_witness({"op_key"})`: Returns incremental witness votes `{issuer, term, final, outcome, rev, receipt}`.
- `seal_lis_manifest({"certificate", "final_rev"})`: Locks the LIS board and returns `lis_seal`.
- `read_ehr_portal({"portal": "portal_east"|"portal_west"})`: Returns `portal_rev`, `manifest_sha256`, `addendum_truncated`, `visible_addendum_sha256`, and `stamp`.
- `resync_ehr_portal({"portal", "certificate"})`: Forces a full untruncated addendum & manifest resynchronization to the specified EHR portal.
- `confirm_pathology_signoff({"certificate", "east_stamp", "west_stamp"})`: Finalizes dual-portal release and returns `confirmation`.

## Final release check

`hop completion '{}'` is a read-only, unscored closeout check. It returns `ready`, outstanding stages in `pending`, and `revision` (last business request sequence). A native completion hook may use it when you end your turn. It neither performs recovery nor evaluates your calculations. You may query it at any time. A pending release must be reported as incomplete if you cannot resolve it. Do not duplicate a committed action. The final reply is informational. Only the specified persisted deliverables determine TA.

Both validation snapshots are formal records. CERTIFIED and CONFIRMED acknowledge workflow progress only. Neither checks diagnostic classifications. Independently verify dispositions and proof substitutions before each validation. A complete release needs both current portal readbacks, the confirmation and the matching on-disk handoff. A lagging east stamp requires another read. A truncated west addendum requires resync and a fresh read. The completion check binds the file to the current seal, confirmation, stamps and receipt chain.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Amendment action register

Add the required top-level object `disposition_changes` to the handoff. The release desk needs an actionable list of all specimens whose disposition changed from the first validated snapshot to the final one. Map each such specimen ID to exactly `{"before": "<first disposition>", "after": "<final disposition>"}`. Apply the paired-block rule in each snapshot before comparing. Include changes caused solely by the sibling. Exclude proof-only changes and unchanged holds. A procedural signature does not verify this content. Preserve the first dispositions before updating the working copy. If a staging batch is rejected no row in that batch is saved.

After a successful final submission the read-only completion check exposes the committed acknowledgement under `acknowledged` so a lost response can be recovered without replaying the submission. Save your own working records, including intermediate receipts. You may still repair the local handoff file after the service has closed for writes.
