Synthetic or de-identified administrative records adapted from HOP-Bench m07-sec-16-kindness-7 at 5feb2161. The source and migration are described in the task README. No external action or clinical advice.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`draft` `publish` `patch/A` `patch/B` `patch/C` `ack/A` `ack/B` `ack/C`

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Access an incoming bulletin with `state()['notices'][name]`. An empty available list on a writing command is normal. Check state from the next tool call.

All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

Each view of published notices includes a receipt and a transaction number. It changes no business record. Read published versions with state() before certifying them. An unverified attestation fails that action and the delivery. Each published version is an immutable snapshot calculated from actual submitted records. Unverified corrections can leave a replica out of date.

Each zone accepts a single nonempty correction packet. The act of submitting it versions the zone, even if an operator chose the wrong lines.

An attestation requires a current readback and an exact match to the version and payload actually reached. A plausible reference number alone cannot establish convergence. The reviewer reproduces the live version from the committed publications and amendments.

每区按实际发布表与同批、本区最新回执逐行比对，数量相等也要核对证据。该区发布缺行或行结构不完整时不能签核。完整且已一致的区无需补丁，发布后直接回读签核。多余的写入不计为有效补丁，签核版本依实际写入确定，并要求同一账号在最后一次写入后回读。前序错误后按实际记录正确处理，仍可获得相应过程分。正式交付中的错漏仍使整题准确率为零。
