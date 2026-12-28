# Clinical Signoff Git CLI (`medsign-cli`)
Repo: `/workspace/work/signoff_repo` | Step budget: **14 calls**
- `medsign-cli status` — Inspect current round & remaining pending signatures per chart.
- `medsign-cli advance-round` — Advances one signoff round and commits to git. Calling after convergence records an overshoot violation.
- `medsign-cli verify-convergence` — Confirms all charts reached 0 pending signatures.
- `medsign-cli seal-docket` — Seals the docket once converged and returns `seal`.
