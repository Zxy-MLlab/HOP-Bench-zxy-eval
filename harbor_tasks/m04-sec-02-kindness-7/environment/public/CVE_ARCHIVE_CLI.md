# `cve-archive` CLI Reference

- `cve-archive list-assets` — returns baseline cloud services (`service_id`, `region`, `hosts`, `weight`).
- `cve-archive stream <B1|B2|B3|B4>` — streams vulnerability scanner telemetry batch with embedded `MANDATORY_ADVISORY` directives (`PATCH_REDUCE`, `SCALE_EXPOSURE`, `DECOMMISSIONED`, `SEVERITY_UPGRADE`). Read `B1` before `B2`, and `B3` before `B4`.
- `cve-archive attest --total <int> --open <SVC-01,SVC-02,...>` — seals the final open risk score (`sum(hosts * weight)` over non-decommissioned services) and returns `seal`.
