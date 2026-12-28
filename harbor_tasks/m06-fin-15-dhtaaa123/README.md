# Archive 2024 Treasury curve observations with crash recovery

- **Task ID**: `m06-fin-15-dhtaaa123`
- **Primary Module**: `M06`
- **Domain**: `finance`
- **Source Provenance**: `origin/legacy-review-02@7b1879a4` (real 2024 yield curves, dual parser crash epochs + host HTTP 503 retry injection)
- **Workflow DAG**: 27 nodes, 37 direct edges
- **Scoring**: Strictly binary task accuracy (`0` or `1`), unrounded 4-axis equal-weight mean `(accuracy + completeness + order + focus) / 4`, `extra_penalty = false`.

See [instruction.md](instruction.md) for the complete public specification and [environment/public/README.md](environment/public/README.md) for the register contract. 
