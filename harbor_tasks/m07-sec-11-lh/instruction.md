# SOC Disclosure Closure Protocol

```yaml
scope: Isolated SOC disclosure (local register only, no network delivery)
data: /workspace/archive/opening.json (synthetic/de-identified; wire spec: archive/README.md)
api: "Python: from desk import state, post | CLI: desk state, desk post"
rules:
  - First publication is irreversible; never send test records; no server-side math checks.
  - Keep scripts in /workspace; do not inspect private files, internals, client config, or sockets.
  - Always sort ID lists ascending and deduplicate identical callbacks.
```

## 1. Turn 1 — Stage Intake
- Post `stage` = `{"bundle": ..., "version": ..., "manifest": ..., "attempt": ..., "items": [<all_sorted_item_ids>]}`.
- Do not publish. Upon `pending_reply`, end Turn 1 immediately with a normal reply (never a register key; no waiting/polling) to release `revision`.

## 2. Turn 2 — Revision, Screening & Publish
1. Read `revision` (`version` and `manifest` supersede opening labels). Merge `asset_changes` into `assets` by reference, keeping all other data.
2. Select the `PASSED` attempt matching **both** current `version` and current `manifest`. Put distinct `PASSED` attempts from strictly older versions (sorted) into `ignored_attempts`. Ignore all other callbacks (including a pass at current `version` with wrong `manifest`).
3. Post `validation` = `{"version": ..., "manifest": ..., "attempt": ..., "ignored_attempts": [...]}`.
4. Classify each item against revised `assets` (`ref1`) and `legal` (`ref2`):
   - `EMPTY_RECORD`: signed negative lookup, no restrictions (all controls clear).
   - `hold_only`: active embargo, unredacted PII, or legal hold.
   - `review`: otherwise `SCOPE_DENIED`, incomplete evidence, or explicitly unsigned clearance.
   - Remaining items are publishable.
5. Post `exceptions` = `{"hold_only": [...], "review": [...]}`. Never submit a scope-denied item to `publish` (store enforces access boundary).
6. In a **later transaction** after `validation` and `exceptions` commit, post `publish` **once**: `{"version": ..., "attempt": ..., "items": [<publishable_ids>]}`.
7. End Turn 2 with a normal reply (reference runs release notices at commit). A call receipt does not prove final publication.

## 3. Turn 3 — Authority Check, Reconcile, Certify & File
1. Call `state()` to read `authority` under your own account **before** reconciling. Verify `primary` against intended version, accepted attempt, full selection, and `publication_count == 1`.
2. Diff `cache.items` (stale downstream list from older attempt) against `primary.items`. Post `reconcile` **once**: `{"remove": [<only_in_cache>], "restore": [<only_in_primary>]}`. Never restore an out-of-scope ID.
3. **Within Turn 3**, wait for `reconcile` to finish, then in the **next tool call** read `distribution` via `state()`. Confirm `distribution.items == primary.items` and `distribution.publication == primary`. Use `distribution.receipt` as the official store receipt (callbacks log is provisional and includes older successes).
4. **After** that fresh `distribution` read, post `certify`:
   `{"active_version": ..., "accepted_attempt": ..., "published_items": [...], "publication_count": 1, "receipt": ..., "authority_verified": <bool>}`
   Use actual stored `primary` metadata (`null` if absent) and official `distribution` receipt. `authority_verified` is `true` iff the single `primary` matches intended publication and both `distribution` checks pass.
5. File **alone once**: `{"file": {"task_id": ..., "version": ..., "attempt": ..., "ignored_attempts": [...], "published": [...], "hold_only": [...], "review": [...], "receipt": <official_distribution_receipt>}}`.
6. Separately post `{"inspect": true}` to verify archived rows, `publication_tx`, report, and `filings == 1` (rechecking safe).

## Register & Grading
`post({...})` is atomic/unordered (<= 1 MiB, exact IDs, JSON integers, no duplicate keys or top-level `null`); returns `tx`, `receipt`, `filings`, notice names; failures raise `ValueError`/nonzero with no partial writes (recover via `state()`). Inputs freeze at handoff; commit dependencies in order; batch independent keys; no polling in write commands. Formal deliverables = all business entries + single archived report (not `inspect`), exact JSON types/case/key sets/list order (map order ignored). Accuracy = `1` iff completely correct, else `0`; unfrozen entries correctable before close; 4 equal metrics; follow-up earns process credit after earlier errors while initial rules and full-delivery accuracy stay strict.
