# Sign the Prime Brokerage margin publication register

Complete the local publication workflow for `PB-MRG-11` (12 items). All item lists must contain distinct item IDs in lexical order.

First turn. End this turn with a reply immediately upon `pending_reply`. Do not wait or poll within this turn. Post `request` as `{"bundle": bundle, "token": token, "ids": sorted_all_item_ids}` using `/workspace/archive/opening.json`. Do not publish yet. Reply so the registry releases `validated`.

Second turn. Read `state()["notices"]["validated"]` in a fresh tool call. Select the highest numeric `version` among `signed: true` and `passed: true` entries in `results` (ignore unsigned proposals and superseded attempts).
- Post `validation` as `{"version": ver, "attempt": winner_attempt, "ignored_attempts": superseded_signed_passed_attempt_ids_by_ascending_version}`.
- Join each manifest row on `ref1` to `primary` and `ref2` to `secondary`:
  - `hold_only` (takes precedence): `embargo_active`, `pii_unredacted`, or `legal_hold` is true.
  - `review`: otherwise `SCOPE_DENIED`, `evidence_complete == false`, or `clearance_signed == false`.
  - `EMPTY_RECORD` is a completed negative search and does not block publication. All remaining items publish.
- Register `hold` and `review` as sorted arrays. `validation`, `hold`, and `review` may share a transaction and must precede `publish`.
- In a **strictly later** transaction, register single-use `publish` as `{"version": ver, "attempt": winner_attempt, "token": winner_token, "published": sorted_published_ids}`.
- Read `state()["notices"]["store"]` in a fresh tool call. The `cache` replica may be stale; verify `authority` (`count == 1`, matching `version` and `published`) and register `certify` as `{"receipt": authority.receipt, "published": sorted_published_ids, "version": ver}`.
- Post `{"file": {"task_id": task, "version": ver, "attempt": winner_attempt, "ignored_attempts": ..., "published": ..., "hold_only": ..., "review": ..., "receipt": authority.receipt}}` **alone once**, then `{"inspect": true}` separately to verify `filings == 1`.

Use `from desk import state, post` or `desk state` / `desk post`. Do not inspect private files. **Accuracy is strictly binary `0` or `1`** (no partial credit). Four metrics are equally weighted with no extra penalty.

Read the `store` notice with `state()` after `publish` and before `certify`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral.
