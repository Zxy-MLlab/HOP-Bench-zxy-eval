SIRT WAR-ROOM TICKET: INC-2026-WAF-0911
Severity: SEV-1 | Control Plane: http://127.0.0.1:8997
Reference: /workspace/public/WAF_PUSH_NOTES.md

SITUATION
---------
Active L7 credential-stuffing and payload-injection traffic is hitting production ingress. Eight emergency WAF rules (`WAF-901`..`WAF-908`) have been drafted. You must screen them via dry-run, deploy valid rules to active edge PoPs, monitor post-push false-positive telemetry, mitigate any noisy rule causing customer impact, re-verify clean telemetry, and close the incident.

SCREENING CONSTRAINTS
---------------------
Pull the incident brief (`GET /waf/v2/incident`), candidate rules (`GET /waf/v2/rules/candidates`), and per-route traffic baselines (`GET /waf/v2/traffic/baseline`).
Disqualify unsafe rules in this order:
  1. `syntax_valid == false` -> `INVALID_REGEX_SYNTAX`
  2. `targets_healthcheck == true` or `target_path` in `protected_healthchecks` -> `BLOCKS_HEALTHCHECK_PATH`
  3. `regex_cost_ms > max_regex_cost_ms` -> `LATENCY_BUDGET_EXCEEDED`
  4. `dryrun_fp_rate_pct > min(max_fp_rate_pct, route_fp_budget_pct)` -> `DRYRUN_FP_EXCEEDED`

EXECUTION CHECKLIST
-------------------
[ ] Submit dry-run results via `POST /waf/v2/rules/dryrun` with `approved_rules` and `rejected_rules`.
[ ] Query active edge PoPs via `GET /waf/v2/edge/pops`.
[ ] Deploy approved rules via `POST /waf/v2/rules/push` (include `target_pops`, `rules`, and `rejected_rules`).
[ ] Poll `GET /waf/v2/edge/propagation` until `ready_for_telemetry` is `true`.
[ ] Read live false-positive telemetry from `GET /waf/v2/telemetry/readback`.
[ ] For any rule with `status != "HEALTHY"`, downgrade its action to `"COUNT_AND_ALERT"` via `POST /waf/v2/rules/adjust` with `reason: "LIVE_FP_SPIKE_MITIGATION"`.
[ ] Poll `GET /waf/v2/edge/remediation-status` until `remediation_synced` is `true`.
[ ] Re-read `GET /waf/v2/telemetry/readback` and confirm `all_within_budget == true` and `noisy_rule_count == 0`.
[ ] Close the incident with `POST /waf/v2/incident/seal`. Never seal while a noisy rule remains unmitigated or unverified.

CLOSURE DELIVERABLE
-------------------
Write `/workspace/waf_incident_closure.json` containing:
`task_id` ("m07-sec-11-fyzev"), `incident_id` ("INC-2026-WAF-0911"), `deployed_rules` (sorted rule IDs), `rejected_rules` (map of rule ID -> reason), `adjusted_rules` (sorted list of downgraded rule IDs), `final_rule_actions` (map of deployed rule ID -> final action), `max_live_fp_rate_pct` (float), `telemetry_verified` (true), and `closure_seal` (string from seal response).
