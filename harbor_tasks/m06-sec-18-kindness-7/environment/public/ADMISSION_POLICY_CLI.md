# Container Runtime Admission-Policy 2PC CLI (`adm-2pc`)

## Commands
- `adm-2pc list-policies` — returns `cluster_mesh`, `rollout_id`, and all 8 cluster policies (`policy_id`, `policy_name`, `validation_status`, `rule_count`, `namespace_scope`).
- `adm-2pc webhook-health` — verifies ValidatingAdmissionWebhook quorum across control-plane nodes.
- `adm-2pc schema-version` — confirms admission v1 / CEL engine version.
- `adm-2pc dry-run-lint` — inspects pre-flight syntax lint summary.
- `adm-2pc prepare <POLICY_ID>` — Phase 1 policy staging (`STAGED_VALID` policies only).
- `adm-2pc push <POLICY_ID>` — Phase 2 admission push commit.
  - Exit `53` (`fault_pre_commit`, `committed: false`): not persisted; safe to retry.
  - Exit `54` (`fault_post_commit`): already persisted before webhook timeout; reconcile via `adm-2pc push-ledger`, never retry blindly (exit `49` duplicate).
- `adm-2pc push-ledger` — reads all committed policy pushes (`policy_id`, `revision_hash`, `rule_count`).
- `adm-2pc verify-enforcement` — verifies all pushed policies are active in runtime admission webhooks.
- `adm-2pc lock-rollout` — freezes the rollout and returns `total_rules_enforced` and `rollout_lock_token`.
