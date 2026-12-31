2024 Treasury curve observations adapted from HOP-Bench `m06-fin-15-dhtaaa123` at `7b1879a4`.

The opening file is read-only at `/workspace/archive/opening.json`. For a JSON snapshot use `desk state`. Python (`from desk import state, post`) and CLI (`desk state` / `desk post`) share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Read back the final filing with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below (flat keys with `/` where shown, no nested wrapper). No separate receipt key exists.

`send` `restore/<batch>` (only batches listed in `outage.parser_exits`) `recover/<batch>` (only batches with non-null `second_crash` in `resumed.recoveries`) `close/B01` `close/B02` `close/B03` `close/B04` `close/B05` `close/B06` `close/B07` `close/B08` `close/B09` `close/B10` `close/B11` `close/B12`

Post the final report alone as `post({"file": report})` **once**, then verify it with `post({"inspect": True})`. Read incoming notices with `state()["notices"][name]`. Writes may fail with transient errors, timeouts, or version conflicts; inspect authoritative state via `desk state` to reconcile persisted records and current `etag` before retrying or filing. When `pending_reply` appears in a response, end the current turn with a reply immediately (do not wait or poll in the same command).

## Scoring (Binary Accuracy, Equal Weights)

All formal deliverable keys and the single archived `file` report must match in exact JSON type, case, list order, and key sets (`inspect` is process-only). **Accuracy is strictly `1` or `0`**: `1` only when every deliverable item and the single filing are completely exact, `0` otherwise (no partial credit). Completeness, Order, and Focus are scored independently in `[0, 1]`. Final reward is the unrounded mean `(accuracy + completeness + order + focus) / 4`. Risks carry no extra penalty.
