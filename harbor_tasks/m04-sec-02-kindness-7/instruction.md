# Cloud Multi-Region Vulnerability SLA — 4-Batch CVE Streaming Audit

You are the **Cloud Security Posture Lead** reconciling open vulnerability risk (`hosts * weight`) across 8 regional cloud services using the `cve-archive` CLI (`/workspace/public/CVE_ARCHIVE_CLI.md`).

## Audit Steps
1. Run `cve-archive list-assets` to load baseline services.
2. Stream all four advisory batches (`B1`, `B2`, `B3`, `B4`), reading `B1` before `B2` and `B3` before `B4`. Apply every `MANDATORY_ADVISORY` directive (`PATCH_REDUCE`, `SCALE_EXPOSURE`, `DECOMMISSIONED`, `SEVERITY_UPGRADE`).
3. Compute `hosts * weight` for each non-decommissioned service, attest via `cve-archive attest --total <int> --open <csv>`, and write `/workspace/cve_sla_ledger.json` with keys `task_id`, `open_services` (sorted), `decommissioned_services` (sorted), `risk_by_service` (dict), `total_risk_score` (integer), and `seal`.
