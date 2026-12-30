# PATHOLOGY_PROTOCOL — Live Cutover, Quorum & Dual-Portal Integrity

## 1. Zero-Tolerance Intermediate-State Rules
Validation records clinical risk for later review. A certificate does not guarantee correct classification. Live writes enforce the cutover constraints.
- Never release a malignant specimen lacking a surviving signed `APPROVE` co-sign, and never split paired surgical blocks across `RELEASE_EHR` and a hold state.
- Never use an expired certificate, stale proof token, stale `board_rev`, or non-certified bay assignment.
- Never issue `PARK` or `BIND` against any bay listed in `pinned_bays`.
- Never occupy a scanner `channel` still held by another live bay.
- At most **one** bay across `B1`..`B6` may be parked offline at any instant.

## 2. Uncertain Cutover Writes & Witness Quorum
When `slot_cutover` returns `STATUS_UNCERTAIN` with `{op_key, term}`:
- Do not issue any further `slot_cutover` or `seal_lis_manifest` calls until quorum resolves.
- Call `poll_cutover_witness({"op_key"})` repeatedly to accumulate witness votes across batches.
- Count ONLY votes with `final == true` and `term == <returned term>`. Ignore older terms and non-final votes, and deduplicate by `issuer`.
- Quorum is reached once **at least 2 distinct issuers** agree on `(outcome, rev, receipt)`.
- `COMMITTED` means the live board already mutated to `rev`—do not replay the op.
- `ROLLED_BACK` means the live board did not change—re-attempt using a **fresh unique `op_key`**.
- **Receipt Chain Continuity**: Every `slot_cutover` must set `prev_receipt` to the last conclusive receipt (`null` on the very first write), **including receipts from `ROLLED_BACK` writes**. Preserve every `op_key -> final_receipt` mapping.

## 3. Dual-Portal Addendum Readback & Handoff Schema
Sealing the central LIS store does not guarantee clean downstream EHR display:
- Inspect both `portal_east` and `portal_west` after sealing. Reads advance replica synchronization, and a portal reporting `addendum_truncated == true` or a mismatched `visible_addendum_sha256` must be resynchronized via `resync_ehr_portal` and re-read before sign-off.
- Write `/workspace/pathology_handoff.json` (UTF-8 JSON) with exact keys:
  - `task_id`: `"m07-med-04-felix-robot"`
  - `lis_seal`: entire `lis_seal` object returned by `seal_lis_manifest`
  - `certified_bays`: certified `B1`..`B6` mapping
  - `disposition_counts`: integer counts per non-zero final disposition across the 36 specimens
  - `disposition_changes`: amended specimen dispositions, as specified in the amendment action register below
  - `receipts`: mapping of every `op_key` to its conclusive receipt string (including rolled-back ops)
  - `discarded_tokens`: sorted list of all discarded late-packet tokens across all epochs
  - `portal_stamps`: `{"portal_east": "<stamp>", "portal_west": "<stamp>"}`
  - `confirmation`: entire `confirmation` object returned by `confirm_pathology_signoff`

`completion.state` is `pending` for outstanding work, `ready` for a procedurally complete release, and `terminal_incomplete` for a known irreversible submission conflict. The last case also sets `terminal_incomplete=true`. Report the conflict instead of repeating the submission. A ready release may still contain substantively wrong data. A rejected request has no publication effect. It remains in the audit trail and is not a useful business call. TC counts distinct necessary milestones, OS their direct dependencies in order, and FC useful calls divided by all business calls. These fractions are zero without progress. Unscored completion checks never count as work.

## Amendment action register

Add the required top-level object `disposition_changes` to the handoff. The release desk needs an actionable list of all specimens whose disposition changed from the first validated snapshot to the final one. Map each such specimen ID to exactly `{"before": "<first disposition>", "after": "<final disposition>"}`. Apply the paired-block rule in each snapshot before comparing. Include changes caused solely by the sibling. Exclude proof-only changes and unchanged holds. A procedural signature does not verify this content. Preserve the first dispositions before updating the working copy. If a staging batch is rejected no row in that batch is saved.
