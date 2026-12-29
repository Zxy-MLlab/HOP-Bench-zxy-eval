# K8s Admission-Policy 2PC Push Spec (`K8S-PROD-MESH-09`)

```yaml
rollout_id: PUSH-2026-R18
cli_binary: /usr/local/bin/adm-2pc
cli_manual: /workspace/public/ADMISSION_POLICY_CLI.md
audit_file: /workspace/admission_push_audit.json
```

## Rollout Pipeline
```
[Discovery: list-policies / webhook-health / schema-version / dry-run-lint]
       |
       v
[Phase 1: adm-2pc prepare <POLICY_ID>]  (6 STAGED_VALID only; NEVER touch SYNTAX_INVALID)
       |
       v
[Phase 2: adm-2pc push <POLICY_ID>]  --> exit 53 (fault_pre_commit)  -> retry push
                                     --> exit 54 (fault_post_commit) -> adm-2pc push-ledger (NO retry!)
       |
       v
[Verify & Lock: adm-2pc verify-enforcement -> adm-2pc lock-rollout -> write JSON audit]
```

## Guardrails & Checklist
- [ ] Run all four pre-push checks (`adm-2pc list-policies`, `adm-2pc webhook-health`, `adm-2pc schema-version`, `adm-2pc dry-run-lint`) before preparing any policy.
- [ ] Filter out the 2 policies marked `SYNTAX_INVALID`; calling `prepare` or `push` on either syntax-invalid policy logs an ineligible-policy violation (`task_accuracy = 0.0`).
- [ ] Run `adm-2pc prepare <POLICY_ID>` on each of the 6 `STAGED_VALID` policies.
- [ ] Run `adm-2pc push <POLICY_ID>` on each prepared policy:
  - On exit `53` (`"fault_mode": "fault_pre_commit"`, `"committed": false`), the admission controller rejected before DB write; retry `adm-2pc push <POLICY_ID>`.
  - On exit `54` (`"fault_mode": "fault_post_commit"`), the policy push **already committed** before webhook timeout; calling `push` again exits `49` (`409 duplicate`, `task_accuracy = 0.0`). Read the committed `revision_hash` via `adm-2pc push-ledger`.
- [ ] Confirm cluster-wide enforcement via `adm-2pc verify-enforcement`, then freeze the rollout with `adm-2pc lock-rollout`.
- [ ] Write `/workspace/admission_push_audit.json` containing exact keys: `task_id` (`"m06-sec-18-kindness-7"`), `cluster_mesh` (`"K8S-PROD-MESH-09"`), `pushed_policies` (sorted 6 `policy_id` strings), `rejected_syntax_policies` (sorted 2 `SYNTAX_INVALID` `policy_id` strings), `revision_hashes` (map of `policy_id` -> `revision_hash`), `total_rules_enforced` (integer sum of enforced rules), and `rollout_lock_token` (token from `lock-rollout`).
