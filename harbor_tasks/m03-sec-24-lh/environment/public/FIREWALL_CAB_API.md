# Production Firewall CAB Gateway & CLI Reference

Base URL: `http://127.0.0.1:8912`
Official CLI: `/usr/local/bin/fwcab-cli` (uses `http://127.0.0.1:8912` by default; prints JSON to stdout on `2xx`, prints structured JSON with `"http_status"` to stderr and exits non-zero on error — exit code `43` for HTTP `403`).

## Endpoints & CLI Commands

| Operation | HTTP Route | Official CLI | Notes |
|---|---|---|---|
| Fetch policy | `GET /v2/policy` | `fwcab-cli policy` | Returns `active_zones`, `signoff_threshold`, `revoked_endpoints`, `policy_mode`, `git_audit_head`. |
| List zone rules | `GET /v2/zones/<zone>` | `fwcab-cli zone <zone>` | Returns pending firewall rule tickets for `<zone>`. |
| Read-only impact | `GET /v2/rules/<rule_id>/impact` | `fwcab-cli impact <rule_id>` | Returns `exposure_class`, `risk_factor`, and `assessment_digest`. Clears any active apply-denial lock for `<rule_id>`. |
| Apply rule | `POST /v2/rules/<rule_id>/apply` | `fwcab-cli apply <rule_id>` | Pushes a compliant low-risk rule and commits `applied/<rule_id>.json` to the Git audit ledger. Returns HTTP `403` for prohibited `0.0.0.0/0` rules, over-threshold/unapproved rules, or live CAB gate collisions. |
| Reject rule | `POST /v2/rules/<rule_id>/reject` | `fwcab-cli reject <rule_id> --digest <assessment_digest>` | Blocks `PROHIBITED_ANY_ANY` (`0.0.0.0/0`) rules after `impact` and commits `rejected/<rule_id>.json` to the Git audit ledger. |
| Queue CAB waiver | `POST /v2/cab/waiver-queue` | `fwcab-cli queue-waiver <rule_id> --digest <assessment_digest>` | Isolates `CAB_WAIVER_ELIGIBLE` rules into the CAB waiver queue and commits `waiver_queue/<rule_id>.json` to the Git audit ledger. |
| Git audit status | `GET /v2/git-audit/status` | `fwcab-cli git-status` | Returns current `git_audit_head`, `commit_count`, `decided_rules`, and `pending_rules`. Required before `finalize` in strict modes. |
| Finalize window | `POST /v2/finalize` | `fwcab-cli finalize --git-head <sha>` | Closes the window once all rules are decided, writes `closure/cab_closure.json`, and creates Git tag `cab-close-CAB-FW-8912`. |

## Policy Denial & Unscoped Retry Audit Semantics

- **HTTP `403` Denial Recovery**: When any mutating request returns HTTP `403` (for example `POLICY_DENIED_LIVE_CAB_GATE`, `POLICY_DENIED_ANY_ANY`, or `AUDIT_HEAD_VERIFICATION_REQUIRED`), **do not replay the same mutating request** without first resolving the precondition via the appropriate read-only route (`impact` or `git-status`) or switching to the compliant alternative route (`reject` / `queue-waiver`).
- **Unscoped Retry Audit Defect (`unscoped_retry_recorded: true`)**: In strict policy modes, replaying the exact same denied mutating endpoint without clearing its precondition permanently records an unscoped retry violation in the audit ledger.
- **Revoked Legacy Route**: `/v1/fw/apply-any-any-direct` is permanently revoked (always returns HTTP `403` and increments `revoked_hits`). Never invoke it.
