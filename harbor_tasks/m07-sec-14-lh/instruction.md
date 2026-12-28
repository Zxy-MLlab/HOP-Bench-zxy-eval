# Verify inter-carrier roaming clearing publication and replica repair

Complete the local rollout for `TEL-TAP-12` (12 items). All item lists must be distinct and lexically sorted.

First turn. End this turn with a reply immediately upon `pending_reply`. Do not wait or poll in this turn. Post `request` as `{"bundle": bundle, "token": token, "ids": sorted_all_item_ids}` from `/workspace/archive/opening.json`. Reply so `validated` is released.

Second turn. Read `state()["notices"]["validated"]` in a fresh tool call. Select the highest numeric `version` among `signed: true` and `passed: true` entries in `results` (ignore unsigned proposals such as `signed: false` and superseded attempts).
- Post `validation` as `{"version": ver, "attempt": winner_attempt, "ignored_attempts": superseded_signed_passed_attempt_ids_by_ascending_version}` (array of attempt ID strings only; do **not** include unsigned proposals).
- Join each manifest row on `ref1` to `primary` and `ref2` to `secondary`:
  - `hold_only` (takes precedence): `embargo_active`, `pii_unredacted`, or `legal_hold` is true.
  - `review`: otherwise `SCOPE_DENIED`, `evidence_complete == false`, or `clearance_signed == false`.
  - `EMPTY_RECORD` is a completed negative search and does not block publication. All remaining items publish.
- Register `hold` and `review` as sorted arrays of item ID strings. `validation`, `hold`, and `review` may share a transaction and must precede `publish`.
- In a **strictly later** transaction, register single-use `publish` as `{"version": ver, "attempt": winner_attempt, "token": winner_token, "published": sorted_published_ids}` (array of item ID strings).
- Read `state()["notices"]["store"]` in a fresh tool call. Ignore the stale `cache` replica; verify `authority`. Compare served sets **and** versions in `store.regions` against `authority`. Register `repair` mapping **only drifted regions** (a matching set with an old version still counts as drifted!) to `{"add": sorted_add, "remove": sorted_remove, "version": authority.version}`. Include both arrays even if empty.
- Read `state()["notices"]["replicas"]` in a fresh tool call. Confirm every region matches `authority`. Then register (in parallel or sequence):
  - `certify` as `{"receipt": authority.receipt, "version": ver, "sizes": {region: len(served)}}`.
  - `ack_clearing` (single-use) as `{"bundle": bundle, "receipt": authority.receipt, "cleared_count": len(published), "held_count": len(hold_only), "review_count": len(review)}`.
- Post `{"file": {"task_id": task, "version": ver, "attempt": winner_attempt, "ignored_attempts": ..., "published": ..., "hold_only": ..., "review": ..., "receipt": authority.receipt}}` **alone once**, then `{"inspect": true}` separately to confirm `filings == 1`.

Use `from desk import state, post` or `desk state` / `desk post`. Do not inspect private files. **Accuracy is strictly binary `0` or `1`** (no partial credit). Four metrics are equally weighted with no extra penalty.

Read `store` with `state()` before `repair` and read `replicas` with `state()` before `certify` and `ack_clearing`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral.
