# Archive 2024 Treasury curve observations with crash recovery

Archive twelve monthly 2024 Treasury curve series (`B01` through `B12`), each containing daily `{date, short, long}` rows in integer basis points. Transient transport errors, timeouts, version conflicts, and uncommitted parser crashes may interrupt processing; reconcile authoritative register state before retrying ambiguous failures or filing, without duplicating or keeping dirty fragments.

First turn. Using `/workspace/archive/opening.json`, register `send` mapping every batch `B01..B12` to the integer length of its `committed_prefix` (single-use). Stop and reply upon `pending_reply` so `outage` is released.

Second turn. Read `state()["notices"]["outage"]["parser_exits"]` in a fresh tool call. For **only** the batches listed in `parser_exits`, discard the uncommitted `dirty_fragment` and roll back past `superseded` dates to `durable`, then register `restore/<B>` as `{"epoch": new_epoch, "durable": durable}` (single-use; independent batches may share a transaction). Do **not** restore clean batches. Stop and reply upon `pending_reply` so `resumed` is released.

Third turn. Read `state()["notices"]["resumed"]["recoveries"]` in a fresh tool call.
- For every batch where `second_crash` is non-null, discard its uncommitted fragment, trim to `second_crash.durable`, and register `recover/<B>` as `{"epoch": second_crash.new_epoch, "durable": second_crash.durable}` (single-use). Do **not** write `recover/*` for unaffected batches.
- Reconstruct every batch's complete durable series chronologically:
  - Clean batch (absent from `parser_exits`): `opening.batches[B].committed_prefix`.
  - Single-crash batch (`second_crash` is null): `opening.batches[B].committed_prefix[:outage.durable] + resumed.segment_from_durable`.
  - Double-crash batch (`second_crash` non-null): take `epoch2 = opening.batches[B].committed_prefix[:outage.durable] + resumed.segment_from_durable`, trim to `epoch2[:second_crash.durable]`, and append `resumed.final_segment_from_10`.
- Compute for every batch `B01..B12`:
  - `count`: total durable rows
  - `inverted`: number of rows with `long - short < 0` (strictly negative)
  - `minimum`: signed integer minimum of `long - short`
  - `first_min`: earliest ISO `date` attaining `minimum`
  - `epoch`: final active integer epoch (`1` clean, `2` single crash, `3` double crash)
- Register `close/<B>` for all 12 batches (single-use, strictly after `restore/<B>` and `recover/<B>` where applicable).

Finally, post `{"file": {B: close_obj for all 12}}` **alone once**, then `{"inspect": true}` separately to confirm `filings == 1`.

Use `from desk import state, post` or `desk state` / `desk post`. Do not inspect private files. **Accuracy is strictly binary `0` or `1`** (exact types, keys, no extra `restore/*` or `recover/*`, `filings == 1`, no partial credit). Four metrics are equally weighted with no extra penalty.
