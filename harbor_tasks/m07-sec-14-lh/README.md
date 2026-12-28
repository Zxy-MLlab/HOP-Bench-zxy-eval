# Verify TEL-TAP-12 roaming clearing rollout

- **Task ID**: `m07-sec-14-lh`
- **Primary Module**: `M07`
- **Domain**: `security`
- **Source Provenance**: `origin/legacy-review-02@7b1879a4` (authentic TEL-TAP-12 + regional replica repair + clearing ack)
- **Workflow DAG**: 10 nodes, 12 direct edges
- **Scoring**: Strictly binary task accuracy (`0` or `1`), unrounded 4-axis equal-weight mean `(accuracy + completeness + order + focus) / 4`, `extra_penalty = false`.

See [instruction.md](instruction.md) for the complete public specification and [environment/public/README.md](environment/public/README.md) for the register contract.

Read `store` with `state()` before `repair` and read `replicas` with `state()` before `certify` and `ack_clearing`. An unsupported confirmation is graded as an incorrect formal record (`accuracy=0`) and does not count as a completed action. A later read cannot validate an earlier submission. Repeated reads are neutral. 
