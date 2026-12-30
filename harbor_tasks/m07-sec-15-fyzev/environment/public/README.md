Synthetic or de-identified administrative records adapted from HOP-Bench m07-sec-15-fyzev at 5feb2161. The source and migration are described in the task README. No external action or clinical advice.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`target` `patch/1` `patch/2` `verification`

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Access an incoming bulletin with `state()['notices'][name]`. An empty available list on a writing command is normal. Only `pending_reply: wave1` requires a turn-ending reply. The desk will resume that session once. Continue in the resumed turn through both waves and final inspection. Read each new notice in its own call. Retain both snapshots for the service statement. The closing object contains final_bundle, repaired_roles, epoch and service_statement as defined in the assignment. If present, `different_regions` flags the affected regions without supplying role corrections.

All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

Each view of published notices includes a receipt and a transaction number. It changes no business record. Read published versions with state() before certifying them. An unverified attestation fails that action and the delivery. Each published version is an immutable snapshot calculated from actual submitted records. Unverified corrections can leave a replica out of date.

An attestation requires a current readback and an exact match to the version and payload actually reached. A plausible reference number alone cannot establish convergence. The reviewer reproduces the live version from the committed publications and amendments.

For each wave compute the minimal patch from that wave’s actual replica maps to the registered target, including any drift still outstanding from the prior wave. A role ID outside the target is removed by mapping it to JSON `null` inside that region's patch. Read each wave before committing its patch. The settled readback must confirm every replica before attestation. Each `applied_epoch` is the epoch at which that region's contents last changed. The archived report uses the global rollout epoch. Correct follow-up can earn process credit after an earlier error. Required initial actions and whole-delivery accuracy still use the original requirements. A wrong or missing formal entry keeps accuracy at zero.
