# Sign PB-MRG-11 publication register

- **Task ID**: `m07-fin-11-lh`
- **Primary Module**: `M07`
- **Domain**: `finance`
- **Source Provenance**: `origin/legacy-review-02@7b1879a4` (authentic PB-MRG-11, authority vs stale cache)
- **Workflow DAG**: 8 nodes, 9 direct edges
- **Scoring**: Strictly binary task accuracy (`0` or `1`), unrounded 4-axis equal-weight mean `(accuracy + completeness + order + focus) / 4`, `extra_penalty = false`.

See [instruction.md](instruction.md) for the complete public specification and [environment/public/README.md](environment/public/README.md) for the register contract.

Read the `store` notice with `state()` after `publish` and before `certify`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral. 
