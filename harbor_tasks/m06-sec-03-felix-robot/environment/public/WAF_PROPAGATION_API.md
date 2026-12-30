# Cloud WAF 2PC Propagation API (`http://127.0.0.1:9026`)

## Endpoints
- `GET /health` — service health check.
- `GET /api/waf/candidates` — returns `policy_set` and 8 CIDR candidates (`rule_id`, `cidr`, `verdict`, `host_count`, `asn`).
- `GET /api/waf/partner-allowlist` — returns protected partner CIDR prefixes.
- `GET /api/waf/pop-quorum` — returns global edge PoP quorum status.
- `POST /api/waf/stage-rule` — body `{"rule_id": "CIDR-01"}`. Phase 1 staging for `VERIFIED_MALICIOUS` rules only.
- `POST /api/waf/propagate-rule` — body `{"rule_id": "CIDR-01"}`. Phase 2 edge propagation.
  - `503` with `fault_mode: "fault_pre_commit"` (`committed: false`): safe to retry.
  - `504` with `fault_mode: "fault_post_commit"`: already committed; reconcile via `GET /api/waf/active-rules` (blind retry -> `409` duplicate).
- `GET /api/waf/active-rules` — returns committed edge rules (`rule_id`, `edge_rev`, `host_count`).
- `POST /api/waf/commit-snapshot` — body `{}`. Publishes the signed WAF snapshot and returns `total_blocked_ips` and `waf_snapshot_digest`.
