# Ticket IAM-ROT-2026-06 — Cloud IAM 3-Window Key Rotation

Rotate compromised keys across 8 service principals (`SP-BILLING-LEDGER` .. `SP-PARTNER-API-GW`) in three windows: `W1_REVOKE`, `W2_REISSUE`, `W3_ATTEST`.

Use `/usr/local/bin/iam-rollover` against `http://127.0.0.1:8986`. Transition formulas and output schema live in `/workspace/public/IAM_ROTATION_PLAYBOOK.md`.

## Constraints
- Every `rollover` wipes `/workspace/work/` and chains `--parent-digest` from the prior window (`genesis_digest` for `W1_REVOKE`).
- `opening` locks with HTTP `410` once `W1_REVOKE` commits.

## Steps
```bash
iam-rollover opening
iam-rollover plan W1_REVOKE
iam-rollover rollover --window W1_REVOKE --parent-digest <GENESIS> --payload '<JSON>'
iam-rollover checkpoint W1_REVOKE
iam-rollover plan W2_REISSUE
iam-rollover rollover --window W2_REISSUE --parent-digest <W1_DIGEST> --payload '<JSON>'
iam-rollover checkpoint W2_REISSUE
iam-rollover plan W3_ATTEST
iam-rollover rollover --window W3_ATTEST --parent-digest <W2_DIGEST> --payload '<JSON>'
iam-rollover checkpoint W3_ATTEST
iam-rollover finalize --final-digest <W3_DIGEST>
```

Write the final ledger to `/workspace/iam_key_rotation_continuity_ledger.json`.
