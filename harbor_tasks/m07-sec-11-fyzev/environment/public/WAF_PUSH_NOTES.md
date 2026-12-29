# WAF Emergency Push Control Plane Notes

Base URL: `http://127.0.0.1:8997`

Routes:
- `GET /health`
- `GET /waf/v2/incident`
- `GET /waf/v2/rules/candidates`
- `GET /waf/v2/traffic/baseline`
- `POST /waf/v2/rules/dryrun` — `{"approved_rules": [...], "rejected_rules": {...}}`
- `GET /waf/v2/edge/pops`
- `POST /waf/v2/rules/push` — `{"target_pops": [...], "rules": [{"rule_id", "target_path", "action"}], "rejected_rules": {...}}`
- `GET /waf/v2/edge/propagation`
- `GET /waf/v2/telemetry/readback`
- `POST /waf/v2/rules/adjust` — `{"rule_id": "...", "new_action": "COUNT_AND_ALERT", "reason": "LIVE_FP_SPIKE_MITIGATION"}`
- `GET /waf/v2/edge/remediation-status`
- `POST /waf/v2/incident/seal` — `{}`
