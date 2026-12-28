# Release GEN-REL-12 and reconcile clinical sites

- **Task ID**: `m07-med-12-lh`
- **Primary Module**: `M07`
- **Domain**: `medical`
- **Source Provenance**: `origin/legacy-review-02@7b1879a4` (authentic GEN-REL-12 + downstream site drift reconciliation)
- **Workflow DAG**: 9 nodes, 10 direct edges
- **Scoring**: Strictly binary task accuracy (`0` or `1`), unrounded 4-axis equal-weight mean `(accuracy + completeness + order + focus) / 4`, `extra_penalty = false`.

See [instruction.md](instruction.md) for the complete public specification and [environment/public/README.md](environment/public/README.md) for the register contract.

Read `store` with `state()` before `reconcile` and read `reconciled` with `state()` before `certify`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral. 
