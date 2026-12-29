# Cloud IAM Key-Compromise 3-Window Rotation Playbook (`IAM-ROT-2026-06`)

CLI Binary: `/usr/local/bin/iam-rollover` (zero-secret wrapper targeting `http://127.0.0.1:8986`)

## 1. CLI Commands
- `iam-rollover opening` — Load the 8 compromised service principals and `genesis_digest`. Returns **410 Gone** after `W1_REVOKE` is committed.
- `iam-rollover plan <W1_REVOKE|W2_REISSUE|W3_ATTEST>` — Retrieve per-principal rotation deltas for a window.
- `iam-rollover rollover --window <WIN> --parent-digest <DIGEST> (--file <PATH> | --payload <JSON>)` — Commit window state, wipe `/workspace/work/`, and lock `opening`.
- `iam-rollover checkpoint <W1_REVOKE|W2_REISSUE|W3_ATTEST>` — Reload persisted state and `rollover_digest` from a prior window.
- `iam-rollover finalize --final-digest <W3_ATTEST_DIGEST>` — Close the 3-window IAM rotation audit.
- `iam-rollover status` — Diagnostic view (not required on the critical path).

## 2. Per-Principal State Transition Rules
Given prior principal state `prev` and window plan entry `p`:
1. `active_keys = prev["active_keys"] - p["revoke_count"] + p["issue_count"]`
2. `revoked_keys = prev["revoked_keys"] + p["revoke_count"]`
3. `key_generation = prev["key_generation"] + p["generation_bump"]`
4. `exposure_score = round(max(0.0, min(100.0, prev["exposure_score"] + p["exposure_delta"])), 1)`
5. `attestation_state = p["next_state"]`
6. `compliance_verdict`:
   - `"NON_COMPLIANT"` if `exposure_score >= 40.0` or `attestation_state in ("COMPROMISED", "REVOKED")`
   - `"PENDING_ATTESTATION"` if `exposure_score < 40.0` and `attestation_state == "REISSUED"`
   - `"COMPLIANT"` if `exposure_score < 15.0` and `attestation_state == "ATTESTED"` and `active_keys >= 1`
   - `"CONDITIONAL"` otherwise
7. Preserve `account`.

## 3. Deliverable Schema (`/workspace/iam_key_rotation_continuity_ledger.json`)
```json
{
  "task_id": "m08-sec-06-realxuzijun",
  "case_id": "IAM-ROT-2026-06",
  "genesis_digest": "GENESIS-IAM-ROTATION-M08-06",
  "window_digests": {
    "W1_REVOKE": "<24-hex>",
    "W2_REISSUE": "<24-hex>",
    "W3_ATTEST": "<24-hex>"
  },
  "final_principals": {
    "<PRINCIPAL_ID>": {
      "account": "prod-fin-01",
      "active_keys": 2,
      "revoked_keys": 4,
      "key_generation": 5,
      "exposure_score": 8.0,
      "attestation_state": "ATTESTED",
      "compliance_verdict": "COMPLIANT"
    }
  },
  "audit_totals": {
    "total_active_keys": 13,
    "total_revoked_keys": 31,
    "compliant_principals": ["..."],
    "conditional_principals": ["..."],
    "non_compliant_principals": [],
    "max_exposure_score": 22.5
  }
}
```
All principal lists in `audit_totals` must be sorted alphabetically.
