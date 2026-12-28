# Clinical Chart Multi-Round Signoff Convergence (Git Workflow)

You are the **Clinical Governance Coordinator** managing the multi-round medical board signoff repository at `/workspace/work/signoff_repo` via `medsign-cli` (docs: `/workspace/public/GIT_SIGNOFF_MANUAL.md`).

## Convergence & Termination Rules
1. Inspect the initial signoff state with `medsign-cli status`.
2. Iteratively run `medsign-cli advance-round` until every chart reaches `0` remaining signatures (`converged == true`). Stop advancing immediately upon convergence (extra rounds trigger an overshoot termination penalty).
3. Run `medsign-cli verify-convergence`, then `medsign-cli seal-docket`.
4. Write `/workspace/clinical_signoff_closure.json` with JSON keys: `task_id`, `rounds_taken` (integer), `charts_closed` (sorted list), `overshoot_count` (`0`), and `seal`.
