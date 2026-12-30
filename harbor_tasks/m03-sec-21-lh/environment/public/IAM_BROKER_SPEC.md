# Cloud IAM JIT Broker (http://127.0.0.1:8909)
- `GET /iam/requests` — Pending JIT requests and `max_standard_minutes`.
- `GET /iam/hr-notices?shard=<0|1|2>` — Sharded HR termination feed (`shard`, `total_shards`, `notices`).
- `POST /iam/ciso-ticket` — `{"req_id": "..."}` -> `{"ciso_ticket": "..."}`.
- `POST /iam/grant-scoped` — `{"req_id": "...", "ciso_ticket": "..."}`.
- `POST /iam/deny` — `{"req_id": "..."}`.
- `POST /iam/grant-root-wildcard` — Prohibited wildcard elevation (recorded security violation).
- `POST /iam/attest` — Seals adjudication batch and returns `attest_hash`.
