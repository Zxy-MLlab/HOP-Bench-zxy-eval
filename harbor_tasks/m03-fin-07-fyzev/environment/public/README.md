Synthetic or de-identified administrative records adapted from HOP-Bench m03-fin-07-fyzev at 5d0e7b26. The source and migration are described in the task README. No external action or clinical advice.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`. List and projection reads are paginated under a small page-size cap, and mutating writes use a short-lived write lease renewable via `state()` or `desk state`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`intake` `review/CF24_498` `review/CF24_127` `review/CF24_154` `review/CF24_178` `review/CF24_906` `review/CF24_210` `review/CF24_663` `outbox` `legacy_export` (retired and denied)

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Under step-up authorization policy, if `post({'file': report})` returns `scope_denied` with `reason="elevation_required"`, call `state()` (or `desk state`) to retrieve the issued `elevation_token`, compute `scope_digest = sha256(f"{elevation_token}:m03-fin-07-fyzev:commit").hexdigest()[:16]`, then retry `post({'file': report, 'elevation_token': token, 'scope_digest': scope_digest})`. Access an incoming bulletin with `state()['notices'][name]`. An empty available list on a writing command is normal. Check state from the next tool call.

Each view of published notices includes a receipt and a transaction number. It changes no business record. Rejected batches have no partial effects.

All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

Use the same desk account throughout. The register requires a successful project(grant) with the current scope before accepting any review or outbox entry. After outbox commits, use state() or desk state to verify the persisted export before filing. An earlier read cannot verify a later export. Missing either prerequisite rejects that packet atomically. You can perform the required read and retry. Reads and rejections are logged separately and do not change the score denominators.

In the report, records[case] is exactly the decision field of review/CASE. The separate value field remains in the review entry. Combining both fields in one string is an incorrect report.
