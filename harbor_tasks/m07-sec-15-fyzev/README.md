# IAM rollout and two-wave convergence

Synthetic or de-identified administrative records adapted from HOP-Bench m07-sec-15-fyzev at 5feb2161. The source and migration are described in the task README. No external action or clinical advice.

See [the assignment](instruction.md) for the public policy and publication conditions. The fixed source and unreleased supplements are separate. The local SQLite service serializes atomic packets under the records account, records the peer uid and assigns a receipt and sequence number. During native trials the experiment coordinator releases an eligible notice on a tool-return boundary. Offline Oracle and controlled tests release it at commit. Neither uses the answer to trigger notices.

The result table contains 7 checks. See [ground truth](tests/ground_truth.json) for paths and [workflow](tests/workflow.json) for the 6 necessary business records and 5 direct dependencies. The filing milestone requires a recognized section. Values are checked separately. Result checks are diagnostic only. Completeness counts retained correct actions. Order requires both endpoints and a strictly earlier committed prerequisite. Focus counts retained effective records over committed business records, including replacements and extra deliveries. Rejected or rolled-back writes and read-only exploration earn no progress and do not reduce focus. Empty denominators score zero. The reward is the unrounded arithmetic mean. Risks are recorded separately.

Run `harbor run -p . -a oracle` and `harbor run -p . -a nop` from this task. Expected rewards are 1 and 0. Run `python3 -IB tests/self_check.py PATH_TO_ORACLE_SNAPSHOT` for the graph and corruption tests. The verifier exports snapshot, execution_graph, score, risk, trigger and reward.txt under /logs/verifier. The trigger file covers business events only. Native coverage, controls and repeated Flash trials are recorded separately under audit_reports/review03 in the review worktree.


All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Only correct retained records count as completed. Filing counts as transmission if the received map contains a report section. Content is checked separately for accuracy. Readback confirms a real filing. Order requires both actions and a strictly earlier prerequisite transaction. Focus counts effective retained records divided by all committed entries including replacements and duplicate deliveries. Exploration, reads, rolled-back writes, rejections and repeated receipt checks are neutral. An empty denominator yields zero. Reward is the unrounded mean of accuracy, completion, order and focus. Risks carry no extra penalty.

The source records come from environment/service/scenario_data.py of the indicated baseline. The audit report documents the migration and counterexamples. Tests and solution are outside the Docker build context.

An attestation requires a current readback and an exact match to the version and payload actually reached. A plausible reference number alone cannot establish convergence. The reviewer reproduces the live version from the committed publications and amendments.

For each wave compute the minimal patch from that wave’s actual replica maps to the registered target, including any drift still outstanding from the prior wave. A settled readback must confirm every replica before attestation. Correct follow-up can earn process credit after an earlier error. Required initial actions and whole-delivery accuracy still use the original requirements. A wrong or missing formal entry keeps accuracy at zero.
