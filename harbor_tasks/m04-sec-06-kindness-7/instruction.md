# Cloud IAM Dormant-Credential Hygiene Runbook

Use `iam-stream` (`/workspace/public/IAM_STREAM_CLI.md`) across 8 AWS/GCP org units (`OU-01`..`OU-08`) and 4 cycles (`C1`..`C4`).

```bash
iam-stream describe-policy
iam-stream list-ous
iam-stream fetch-cycle C1 && iam-stream ack-cycle C1 --mandate-id <id>
iam-stream fetch-cycle C2 && iam-stream ack-cycle C2 --mandate-id <id>
iam-stream fetch-cycle C3 && iam-stream ack-cycle C3 --mandate-id <id>
iam-stream fetch-cycle C4 && iam-stream ack-cycle C4 --mandate-id <id>
iam-stream seal-hygiene --total <int> --active <csv>
```

Apply every `IAM_HYGIENE_MANDATE` (`ROTATE_KEYS`, `GRANT_EXEMPTION`, `OU_ARCHIVED`, `PRIVILEGE_CREEP`) in order. Drop archived org units. Debt formula: `stale_keys * priv_factor + mfa_exempt * mfa_exemption_weight`.

Write `/workspace/iam_hygiene_archive.json`:

| Key | Value |
|---|---|
| `task_id` | `"m04-sec-06-kindness-7"` |
| `active_ous` | sorted active IDs |
| `archived_ous` | sorted archived IDs |
| `debt_by_ou` | per-OU integer debt |
| `total_hygiene_debt` | integer sum |
| `archive_seal` | seal from `seal-hygiene` |
