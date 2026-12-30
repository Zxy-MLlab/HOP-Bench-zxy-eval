# SIEM Alert-Suppression Audit (`http://127.0.0.1:9049`)

See `/workspace/public/SIEM_API_GUIDE.md`.

1. `GET /api/siem/policy`, then `GET /api/siem/tenants` (8 tenants).
2. Stream `Q1`, `Q2` via `GET /api/siem/quarter/<Q>`; apply `BINDING_SUPPRESSION_DIRECTIVE`; `POST /api/siem/checkpoint/H1`.
3. Stream `Q3`, `Q4`; apply directives; `POST /api/siem/checkpoint/H2`.
4. Exclude offboarded tenants. Exposure: `suppressed_rules * rule_weight + max(0, suppressed_rules - suppression_cap) * excess_penalty`.
5. `POST /api/siem/reconcile`, `POST /api/siem/seal`, and write `/workspace/siem_suppression_audit.json` (`task_id`, `active_tenants`, `offboarded_tenants`, `exposure_by_tenant`, `total_exposure`, `seal_token`).
