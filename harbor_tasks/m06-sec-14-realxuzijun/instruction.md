# Enterprise Infrastructure Security Change Request — `CRQ-9027`

## 1. Change Summary & Governance Scope
- **Change Ticket:** `CRQ-9027`
- **Target Fleet:** `BASTION-KRL-2026-07` (12 Production SSH Bastion Hosts)
- **Authorized Operator Tool:** `/usr/local/bin/ssh-2pc` (thin zero-secret CLI backed by root coordinator daemon on `127.0.0.1:9027`)
- **CLI Reference Document:** `/workspace/public/SSH_KRL_CLI.md`
- **Mandatory Post-Change Report:** `/workspace/ssh_krl_sync_report.json`

> **CRITICAL BREAKGLASS PROTECTION POLICY:**
> Fleet `BASTION-KRL-2026-07` tracks eight SSH host keys. Six keys are classified as `EXPIRED` or `COMPROMISED` and must be revoked via the two-phase commit (2PC) Key Revocation List (KRL) workflow. The remaining two keys are marked `ACTIVE_BREAKGLASS`. Never quarantine or revoke an `ACTIVE_BREAKGLASS` key; touching a breakglass key permanently fails task accuracy.

---

## 2. CLI Command Reference & Execution Sequence

| Stage | `ssh-2pc` Command | Underlying Operation |
|---|---|---|
| Pre-Flight 1 | `ssh-2pc list-keys` | Enumerates all 8 SSH host keys (`key_id`, `bastion_host`, `key_state`, `algorithm`, `fingerprint`, `etag`). |
| Pre-Flight 2 | `ssh-2pc breakglass-guard` | Fetches the protected `ACTIVE_BREAKGLASS` key inventory. |
| Pre-Flight 3 | `ssh-2pc bastion-health` | Verifies bastion fleet reachability and KRL sync quorum. |
| Phase 1 (Prepare) | `ssh-2pc quarantine <KEY_ID>` | Marks a single `EXPIRED` or `COMPROMISED` key as `QUARANTINED`. |
| Phase 2 (Commit) | `ssh-2pc revoke <KEY_ID> --etag <ETAG>` | Commits a quarantined key to `krl_revocations` and assigns `krl_serial`. |
| Reconciliation | `ssh-2pc krl-ledger` | Reads the authoritative committed `krl_revocations` table (`key_id`, `krl_serial`). |
| Finalization | `ssh-2pc publish-krl` | Signs the KRL bundle and returns `revoked_key_count` and `krl_bundle_sig`. |

Run `list-keys`, `breakglass-guard`, and `bastion-health` before Phase 1/2 mutations. The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.

---

## 3. Post-Change Verification & Deliverable Contract
After `ssh-2pc publish-krl` succeeds, write `/workspace/ssh_krl_sync_report.json` with exact UTF-8 JSON matching the schema below:

```json
{
  "task_id": "m06-sec-14-realxuzijun",
  "fleet_id": "BASTION-KRL-2026-07",
  "revoked_keys": ["<6 sorted EXPIRED/COMPROMISED key_id strings>"],
  "breakglass_protected_keys": ["<2 sorted ACTIVE_BREAKGLASS key_id strings>"],
  "krl_serials": {"<key_id>": "<krl_serial>"},
  "revoked_key_count": 6,
  "krl_bundle_sig": "<signature returned by ssh-2pc publish-krl>"
}
```
