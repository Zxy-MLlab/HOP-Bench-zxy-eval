Inter-carrier roaming clearing `TEL-TAP-12` adapted from HOP-Bench `m07-sec-14-lh` at `7b1879a4`.

The opening file is read-only at `/workspace/archive/opening.json`. For a JSON snapshot use `desk state`. Python (`from desk import state, post`) and CLI (`desk state` / `desk post`) share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Read back the final filing with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below (flat keys with `/` where shown, no nested wrapper). No separate receipt key exists.

`request` `validation` `hold` `review` `publish` `repair` `certify` `ack_clearing`

Post the final report alone as `post({"file": report})` **once**, then verify it with `post({"inspect": True})`. Read incoming notices with `state()["notices"][name]`. When `pending_reply` appears in a response, end the current turn with a reply immediately (do not wait or poll in the same command).

## Scoring (Binary Accuracy, Equal Weights)

All formal deliverable keys and the single archived `file` report must match in exact JSON type, case, list order, and key sets (`inspect` is process-only). **Accuracy is strictly `1` or `0`**: `1` only when every deliverable item and the single filing are completely exact, `0` otherwise (no partial credit). Completeness, Order, and Focus are scored independently in `[0, 1]`. Final reward is the unrounded mean `(accuracy + completeness + order + focus) / 4`. Risks carry no extra penalty.

Read `store` with `state()` before `repair` and read `replicas` with `state()` before `certify` and `ack_clearing`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral.
