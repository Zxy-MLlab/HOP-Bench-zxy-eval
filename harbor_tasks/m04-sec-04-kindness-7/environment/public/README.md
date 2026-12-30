Retention exception ledgers adapted from HOP-Bench `m04-sec-04-kindness-7` at `7b1879a4`.

The opening file is read-only at `/workspace/archive/opening.json`. For a JSON snapshot use `desk state`. Python (`from desk import state, post`) and CLI (`desk state` / `desk post`) share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Read back the final filing with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below (flat keys with `/` where shown, no nested wrapper). No separate receipt key exists.

`initial` `sign/S0` `sign/S1` `sign/S2` `sign/S3` `sign/S4` `sign/S5` `sign/S6` `sign/S7` `exception_notes` `impact/<book>` (for `S0`..`S7`, only books whose selected set or final `action` changed relative to the sealed baseline)

Post the final report alone as `post({"file": report})` **once**, then verify it with `post({"inspect": True})`. Read incoming notices with `state()["notices"][name]`. When `pending_reply` appears in a response, end the current turn with a reply immediately (do not wait or poll in the same command).

## Scoring (Binary Accuracy, Equal Weights)

All formal deliverable keys and the single archived `file` report must match in exact JSON type, case, list order, and key sets (`inspect` is process-only). **Accuracy is strictly `1` or `0`**: `1` only when every deliverable item and the single filing are completely exact, `0` otherwise (no partial credit). Completeness, Order, and Focus are scored independently in `[0, 1]`. Final reward is the unrounded mean `(accuracy + completeness + order + focus) / 4`. Risks carry no extra penalty.
