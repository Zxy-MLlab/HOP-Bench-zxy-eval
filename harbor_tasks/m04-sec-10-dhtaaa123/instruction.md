# Multi-Tenant DR Replica Billing & Generational Retirement Offsets (JSON-RPC CLI)

Use `dr-billing-rpc --call '<json-rpc-2.0>'` (`/workspace/public/DR_BILLING_RPC_SPEC.md`) to read `catalog.get`, inspect all 3 `directives.chunk` streams for `DIRECTIVE` billing offsets and retired tenants (`seal_hold`), commit via `audit.commit`, and write `/workspace/dr_replica_billing_report.json` (`task_id`, `kept_ids`, `net_value`, `seal`).
