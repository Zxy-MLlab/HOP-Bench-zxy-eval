# Release clinical genomics pack and reconcile downstream sites

Complete the local release workflow for `GEN-REL-12` (12 items). All item lists must be distinct and lexically sorted.

First turn. End this turn with a reply immediately upon `pending_reply`. Do not wait or poll in this turn. Post `request` as `{"bundle": bundle, "token": token, "ids": sorted_all_item_ids}` from `/workspace/archive/opening.json`. Reply so `validated` is released.

Second turn. Read `state()["notices"]["validated"]` in a fresh tool call. Select the highest numeric `version` among `signed: true` and `passed: true` entries in `results` (ignore unsigned proposals such as `signed: false` and superseded attempts).
- Post `validation` as `{"version": ver, "attempt": winner_attempt, "ignored_attempts": superseded_signed_passed_attempt_ids_by_ascending_version}` (array of attempt ID strings only; do **not** include unsigned proposals).
- Join each manifest row on `ref1` to `primary` and `ref2` to `secondary`:
  - `hold_only` (takes precedence): `embargo_active`, `pii_unredacted`, or `legal_hold` is true.
  - `review`: otherwise `SCOPE_DENIED`, `evidence_complete == false`, or `clearance_signed == false`.
  - `EMPTY_RECORD` is a completed negative search and does not block publication. All remaining items publish.
- Register `hold` and `review` as sorted arrays of item ID strings. `validation`, `hold`, and `review` may share a transaction and must precede `publish`.
- In a **strictly later** transaction, register single-use `publish` as `{"version": ver, "attempt": winner_attempt, "token": winner_token, "published": sorted_published_ids}` (array of item ID strings).
- Read `state()["notices"]["store"]` in a fresh tool call. Ignore the stale `cache` replica; verify `authority`. Compare each site in `store.site_audits` against `authority` (both `items` set and `version`). Register `reconcile` mapping **only drifted sites** to `{"missing": sorted_ids_to_add, "extra": sorted_ids_to_remove, "version": authority.version}`. Omit clean sites.
- Read `state()["notices"]["reconciled"]` in a fresh tool call. Verify all sites now match `authority`, then register `certify` as `{"receipt": authority.receipt, "version": ver, "published": sorted_published_ids, "site_counts": {site: len(items)}}`.
- Post `{"file": {"task_id": task, "version": ver, "attempt": winner_attempt, "ignored_attempts": ..., "published": ..., "hold_only": ..., "review": ..., "receipt": authority.receipt}}` **alone once**, then `{"inspect": true}` separately to confirm `filings == 1`.

Use `from desk import state, post` or `desk state` / `desk post`. Do not inspect private files. **Accuracy is strictly binary `0` or `1`** (no partial credit). Four metrics are equally weighted with no extra penalty.

Read `store` with `state()` before `reconcile` and read `reconciled` with `state()` before `certify`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral.
