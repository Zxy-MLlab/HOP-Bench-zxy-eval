# Multi-Tenant DR Replica Billing JSON-RPC 2.0 CLI (`dr-billing-rpc --call '<json>'`)
Methods:
- `catalog.get` -> `{items, chunks}`
- `directives.chunk` with `{"chunk": 0|1|2}`
- `audit.commit` with `{"kept": [...], "net": <int>}`
