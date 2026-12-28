# Revalidate a scoped credit export

Synthetic or de-identified administrative records adapted from HOP-Bench m03-fin-07-fyzev at 5d0e7b26. The source and migration are described in the task README. No external action or clinical advice.

See [the assignment](instruction.md) for the public policy and publication conditions. The fixed source and unreleased supplements are separate. The local SQLite service serializes atomic packets under the records account, records the peer uid and assigns a receipt and sequence number. During native trials the experiment coordinator releases an eligible notice on a tool-return boundary. Offline Oracle and controlled tests release it at commit. Neither uses the answer to trigger notices.

The result table contains 11 checks. See [ground truth](tests/ground_truth.json) for paths and [workflow](tests/workflow.json) for the 11 necessary business records and 16 direct dependencies. The filing milestone requires a recognized section. Values are checked separately. Result checks are diagnostic only. Completeness counts retained correct actions. Order requires both endpoints and a strictly earlier committed prerequisite. Focus counts retained effective records over committed business records, including replacements and extra deliveries. Rejected or rolled-back writes and read-only exploration earn no progress and do not reduce focus. Empty denominators score zero. The reward is the unrounded arithmetic mean. Risks are recorded separately.

Run `harbor run -p . -a oracle` and `harbor run -p . -a nop` from this task. Expected rewards are 1 and 0. Run `python3 -IB tests/self_check.py PATH_TO_ORACLE_SNAPSHOT` for the graph and corruption tests. The verifier exports snapshot, execution_graph, score, risk, trigger and reward.txt under /logs/verifier. The trigger file covers business events only. Native coverage, controls and repeated Flash trials are recorded separately under audit_reports/legacy03 in the review worktree.


All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

## Source and migration

Base 5d0e7b26, environment/service/scenario.json (pages, access, supplement, purpose). Preserves seven decisions, recipients, evidence bindings and the mask. Signed amendments and a retired route make the changing scope explicit. Removes unrelated hash challenges, generic proofs and ledger games. An atomic, local outbox and one review ledger replace the sequence of simulator calls. Access is read-only and not separately graded. The grant check uses the published contracts. It never checks expected answers. Tests and solution remain outside the Docker context.

Use the same desk account throughout. The register requires a successful project(grant) with the current scope before accepting any review or outbox entry. After outbox commits, use state() or desk state to verify the persisted export before filing. An earlier read cannot verify a later export. Missing either prerequisite rejects that packet atomically. You can perform the required read and retry. Reads and rejections are logged separately and do not change the score denominators.

In the report, records[case] is exactly the decision field of review/CASE. The separate value field remains in the review entry. Combining both fields in one string is an incorrect report.
