Synthetic or de-identified administrative records adapted from HOP-Bench m07-med-07-kindness-7 at ced432a2. The source and migration are described in the task README. No external action or clinical advice.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`draft/east` `draft/east2` `draft/west` `draft/west2` `publication` `cases/east` `attest/east` `cases/east2` `attest/east2` `cases/west` `attest/west` `cases/west2` `attest/west2`

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Access an incoming bulletin with `state()['notices'][name]`. A pending_reply is a request to finish the current turn. Otherwise an empty available list on a writing command is normal. Check state from the next tool call.

Each view of published notices includes a receipt and a transaction number. It changes no business record. Rejected batches have no partial effects.

All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

Order compares separate committed transactions. Keep prerequisites and dependent records in separate posts, even in a single script. Atomic batches are available for independent entries. All notices are in the notices map of state().

The publisher must read back publication before returning the middle turn, and before the first custody action in a continuous run. The authority includes the retained publication. Use its actual per-unit counts for cases and proof controls. For missing IDs use zero on the absent side. A version mismatch has no valid attestation. Correct follow-up can earn process credit after an earlier error. Required initial actions and whole-delivery accuracy still use the original requirements. A wrong or missing formal entry keeps accuracy at zero.
