# TOOL_GUIDE — Cold-Chain & State IIS Gateway (`hop`)

Invoke via `hop <operation> '<JSON>'`.
- `get_coldchain_policy({})`: Returns active `epoch`, `budget`, `pins`, `already_acked_vxu`, and numeric thresholds.
- `fetch_coldchain_feed({"source": "telemetry"|"potency"|"calibration", "page": 1..6})`: Returns `{epoch, source, page, packets}`.
- `drain_late_telemetry({})`: Drains late/out-of-order packets for the active epoch; track all discarded stale tokens.
- `resolve_potency_ticket({"ticket"})`: Resolves potency `TIMEOUT` -> `{ticket, lot_id, potency_result, assay_token}`.
- `stage_lot_dispositions({"rows": [...]})`: Upserts 1..12 rows with exact keys `{lot_id, status, excursion_min, proof: {telemetry, potency, calibration}}`.
- `stage_freezer_plan({"freezers": {"H1A": "VAX-01", ..., "H6B": "..."}})`: Stages the 12-slot optimal allocation.
- `validate_coldchain_plan({})`: Returns `TELEMETRY_REVISED` (new epoch, `new_budget`, `changed_pages`, expired cert) or `APPROVED_FOR_DISPATCH` (`certificate`, `certified_freezers`).
- `get_live_freezers({})`: Returns `board_rev`, `last_receipt`, `pinned_slots`, and live `freezers`.
- `dispatch_freezer_op({"certificate", "board_rev", "op_key", "slot", "action", "prev_receipt", ...})`: `THAW_PARK` takes a freezer offline; `LOAD_LOT` binds certified `lot_id` & `ch`. Returns `APPLIED` or `UNKNOWN_ACK` (`op_key`, `term`).
- `poll_iis_quorum({"op_key"})`: Returns incremental IIS validator votes `{node, term, final, outcome, rev, receipt}`.
- `push_vxu_batch({"certificate", "hl7_msg_ids": [...]})`: Submits unacknowledged `RELEASE_IIS` HL7 VXU message IDs.
- `read_iis_replica({"node": "state_primary"|"cdc_mirror"})`: Reads replica watermark, `converged`, `ledger_sha256`, and `stamp`.
- `sync_iis_mirror({"certificate"})`: Triggers flush on `cdc_mirror`.
- `seal_coldchain_ledger({"certificate", "primary_stamp", "mirror_stamp"})`: Seals the IIS ledger and returns `iis_seal`.

## Final release check

`hop completion '{}'` is a read-only, unscored closeout check. It returns `ready`, outstanding stages in `pending`, and `revision` (last business request sequence). A native completion hook may use it when you end your turn. It neither performs recovery nor evaluates your calculations. You may query it at any time. A pending release must be reported as incomplete if you cannot resolve it. Do not duplicate a committed action. The final reply is informational. Only the specified persisted deliverables determine TA.

The two validation snapshots and the final handoff are formal records. A VXU batch must contain distinct IDs. Wait for the final board, settled dispatches and complete VXU transmission before requesting mirror sync. A flush acknowledgement is provisional. Obtain converged primary and mirror readbacks of the same current revision and digest before sealing, in either order. A stale stamp cannot close the ledger. The completion check binds the file to the current seal and receipt chain.

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Uncertain dispatch register

Add the required top-level object `uncertain_outcomes` to the handoff. For every dispatch that returned UNKNOWN_ACK, map its exact operation key to `"APPLIED"` or `"ABORTED"` as proven by quorum, excluding synchronous operations. This separates rolled-back custody transfers from applied ones even though both have receipts. Keep both in the receipt chain.

`poll_iis_quorum` returns `state="pending"` with an incremental batch, or `state="settled"` with the complete matching final votes and `terminal=true`. Stop requesting that key when settled. A lost final response can be recovered by reading the same key again. This returns the same final evidence with `replayed=true`, adds no business progress and is a redundant call for FC. A mirror read with `action="sync_iis_mirror"` needs a flush followed by another read. Repeating a stale mirror read alone cannot flush it. Stage only integer excursion minutes and distinct lot IDs in each batch. A rejected staging batch saves no rows.

After a successful final submission the read-only completion check exposes the committed acknowledgement under `acknowledged` so a lost response can be recovered without replaying the submission. Save your own working records, including intermediate receipts. You may still repair the local handoff file after the service has closed for writes.
