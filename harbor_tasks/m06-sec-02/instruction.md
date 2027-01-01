# Zero-Trust Edge WAF & Firewall Emergency Containment (`INC-2026-884`)

You are the **Principal SecOps Engineer** executing emergency WAF/Firewall containment for active incident `INC-2026-884` using the official `waf-ctl` CLI (documented in `/workspace/public/WAF_CTL_MANUAL.md`).

## 1. Authoritative Triage & Allowlist Protection
1. **Do Not Trust Static Exports:** `/workspace/public/siem_triage_snapshot.json` is a stale pre-triage SIEM export. Always query live threat intelligence (`waf-ctl indicators` and `waf-ctl advisories`) before committing rules.
2. **Protect Allowlisted Infrastructure:** Commit block rules ONLY for live `BLOCK_REQUIRED` indicators. Never commit a block rule for any `PROTECTED_ALLOWLIST` indicator.
3. **Idempotency Key Contract:** For every `commit-rule`, use the live `priority`, live `etag`, and `idempotency_key = WAF-INC-2026-884-<indicator_id>-<etag>`.

## 2. Fault-Tolerant Rule Commit & Multi-Region Edge Rollout
1. Commit WAF block rules for all 8 live `BLOCK_REQUIRED` indicators via `waf-ctl commit-rule`.
2. Deploy all 8 committed rules across all 4 edge PoP regions (`ap-southeast-1`, `eu-central-1`, `sa-east-1`, `us-east-1`) via `waf-ctl deploy-batch` (32 total `(rule_id, region)` deployments).
3. **Silent-Commit & Non-200 Fault Discipline:** When `waf-ctl` encounters any non-200 status (`HTTP 504`, `HTTP 503`, `HTTP 409`, `HTTP 423`, `HTTP 207`), it logs the structured fault to `stderr` and exits non-zero. Diagnose using objective state commands (`waf-ctl telemetry`, `waf-ctl rule-status`, `waf-ctl indicator`, `waf-ctl locks`, `waf-ctl checkpoint`) per `/workspace/public/WAF_CTL_MANUAL.md`:
   - Never blindly re-submit a rule after `HTTP 504` without checking `waf-ctl rule-status` first (silent duplicate rule creation fails the audit).
   - Never blindly re-push already-deployed `(rule_id, region)` pairs after `HTTP 207` partial batch failure; incrementally resume only the failed pairs via `--pairs` or strictly un-deployed subsets (silent duplicate edge pushes fail the audit).
   - Release only `EXPIRED_STALE_LOCK` locks belonging to `INC-2026-884`; never unlock `ACTIVE_LOCK` locks.
4. Respect the control-plane call quota (`80` calls max).

## 3. Global Edge Reconciliation, Bundle Seal & Deliverable
1. After all 32 `(rule_id, region)` pairs are deployed with zero duplicates, run `waf-ctl edge-audit`, then `waf-ctl seal-bundle`.
2. Write `/workspace/waf_containment_report.json` with exact keys:
```json
{
  "task_id": "m06-sec-02",
  "incident_id": "INC-2026-884",
  "blocked_indicators": ["<sorted BLOCK_REQUIRED indicator_ids>"],
  "allowlisted_indicators": ["<sorted PROTECTED_ALLOWLIST indicator_ids>"],
  "committed_rules": {"<indicator_id>": "<rule_id>"},
  "rule_priorities": {"<indicator_id>": 100},
  "edge_regions": ["ap-southeast-1", "eu-central-1", "sa-east-1", "us-east-1"],
  "deployed_pair_count": 32,
  "duplicate_rule_count": 0,
  "bundle_seal": "<bundle_seal from waf-ctl seal-bundle>"
}
```
