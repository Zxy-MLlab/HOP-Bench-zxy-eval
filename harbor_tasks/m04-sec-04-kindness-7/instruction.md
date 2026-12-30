# Dual-version retention policy and exception freeze propagation

Reconcile eight security retention ledgers (`S0` through `S7`, 513 rows each). Retain the opening rules and first four books through handoff.

Standing rules:
- Each row has `{ref, v, months, hold, copies}` and some rows carry an `exception` field naming a `ref` to exclude globally across all loaded ledgers.
- Exclude any row whose `ref` is named as an `exception` anywhere in the loaded ledgers, and any row with `hold == true`.
- Select remaining rows with `months >= threshold`, where `v == 1` uses `before` (default `8`) and `v == 2` uses `after` (default `12`).
- Local `volume` is the sum of `copies` over selected rows. `action` is `"hold"` if selected row count `> 250` or its `parent`'s `action` is `"hold"`, else `"eligible"`. Parent decisions never change counts or volume.
- Book digest is `sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()` where `rows` is the **entire raw list of all 513 rows** of that book (not filtered/selected rows), using Python default separators `", "` and `": "` and `sort_keys=True`.

First turn. End this turn with a reply immediately upon `pending_reply`. Do not wait or poll within this turn. Using `/workspace/archive/opening.json` (`first_four`: `S0..S3`), register `initial` mapping each of `S0..S3` to `{"digest": sha256, "count": selected_count, "volume": volume_sum}` using default thresholds (`8`/`12`) and exceptions found in `first_four`. This is single-use. Then reply so the office releases `amendment`.

Second turn. Read `state()["notices"]["amendment"]` (`last_four`: `S4..S7`, retroactive `patch` thresholds for named books, provisional `backcheck` pairs at revision 1, and `change_pages`).
1. First compute the **sealed baseline** across all 8 books (`S0..S7`) using `patch` thresholds and global `exception` refs across all 8 books. Register `sign/<book>` as `{"digest": sha256, "version": 2}` for all 8 books, committing every parent **in a strictly earlier transaction** than its child (`parents`: `S4<-S2`, `S5<-S0`, `S6<-S3`, `S7<-S1`). Independent books may share a transaction.
2. Once all 8 `sign/*` are committed, read `state()["notices"]["dockets"]` in a fresh tool call.
3. Resolve the final sample pairs by starting with `backcheck` (revision 1) and applying `change_pages` entries where `status == "signed"` and `revision` is strictly greater than the current revision for that key (ignore `pending`/`withdrawn`). Compute `sample_delta[key] = row[current].months - row[baseline].months` using raw `months` (even if excluded). Register `exception_notes` mapping every key with `sample_delta > 0` to its signed integer delta (single-use).
4. Gather dockets **only** for keys with `sample_delta > 0`. Merge `issued` orders globally by `id`, ignore `pending`, and remove every `id` listed in any collected `withdrawn` array. Each remaining active order sets a `minimum` months floor for its `book` and `version == row.v` (take `max` with amended/default threshold). Recompute counts, volumes, and inherited `action` on a working copy (never mutate sealed digests).
5. Register `impact/<book>` as `{"refs": sorted_changed_refs, "action": final_action}` **only** for books whose selected set, individual contribution, or final `action` changed relative to the sealed calculation (if both parent and child are impacted, record parent strictly before child; do **not** write `impact/*` for unaffected books).

Finally, post `{"file": {"counts": {b: count}, "volume": {b: vol}, "action": {b: act}, "sample_delta": {k: delta}}}` (with **all 8 keys `S0..S7`** in each map, including negative/zero `sample_delta` values) **alone once**, then `{"inspect": true}` separately to confirm `filings == 1`.

A reference copy of `opening.json` is attached at the turn-two handoff so context stays self-contained across compaction. Use `from desk import state, post` or `desk state` / `desk post`. Do not inspect private files. **Accuracy is strictly binary `0` or `1`** (no partial credit). Four metrics are equally weighted with no extra penalty.
