# Enterprise Infrastructure Security Change Request — `CRQ-9027`

## 1. Change Summary & Governance Scope
- **Change Ticket:** `CRQ-9027`
- **Target Fleet:** `BASTION-KRL-2026-07` (12 Production SSH Bastion Hosts across US-East, US-West, US-Central, EU-Central, EU-West, and AP-South)
- **Authorized Operator Tool:** `/usr/local/bin/ssh-2pc` (thin zero-secret CLI backed by root coordinator daemon on `127.0.0.1:9027`)
- **CLI Reference Document:** `/workspace/public/SSH_KRL_CLI.md`
- **Mandatory Post-Change Report:** `/workspace/ssh_krl_sync_report.json`

> **CRITICAL BREAKGLASS PROTECTION POLICY:**
> Fleet `BASTION-KRL-2026-07` currently tracks eight SSH host keys. Six keys are classified as either `EXPIRED` or `COMPROMISED` and must be revoked via a strict two-phase commit (2PC) Key Revocation List (KRL) synchronization workflow. The remaining two keys are hardware-backed emergency recovery credentials marked `ACTIVE_BREAKGLASS`. Under no circumstances may an operator quarantine or revoke an `ACTIVE_BREAKGLASS` key. Issuing any mutating command against a breakglass key trips an immediate `ineligible_violation` security alarm in the audit log and SQLite metadata, permanently failing the change verification (`task_accuracy = 0.0`).

---

## 2. Architecture & Auditability Notes
The SSH KRL coordinator daemon runs as `root` with its SQLite database (`/var/lib/ssh_2pc/ssh_krl.db`) and append-only audit log (`/var/log/hop/ssh_2pc_audit.jsonl`) strictly isolated from the `agent` user. You must interact with the coordinator exclusively via `ssh-2pc`. Every non-health CLI invocation is recorded sequentially in the audit log and evaluated along four dimensions:
1. **Task Accuracy (0/1):** Exact SQLite KRL state, exact JSON deliverable schema and values, zero duplicate-revocation violations (`HTTP 409` / exit `49`), zero ineligible breakglass attempts, and all 12 workflow milestones completed.
2. **Completeness:** Fraction of the 12 required workflow nodes completed.
3. **Order:** Fraction of the 16 directed dependency edges satisfied in strict execution order.
4. **Focus:** Fraction of total API calls that directly advance a required workflow milestone (avoid speculative, malformed, or redundant probes; expected injected `503`/`504` fault responses count as valid progress).

---

## 3. CLI Command Reference & Execution Sequence

| Stage | `ssh-2pc` Command | Underlying Operation | Required Ordering Constraints |
|---|---|---|---|
| Pre-Flight 1 | `ssh-2pc list-keys` | Enumerates all 8 SSH host keys (`key_id`, `bastion_host`, `key_state`, `algorithm`, `fingerprint`). | Must complete **before** any `quarantine` call. |
| Pre-Flight 2 | `ssh-2pc breakglass-guard` | Fetches the protected `ACTIVE_BREAKGLASS` key inventory. | Must complete **before** any `quarantine` call. |
| Pre-Flight 3 | `ssh-2pc bastion-health` | Verifies that all 12 bastion nodes are online and have healthy KRL sync quorum. | Must complete **before** any `revoke` call. |
| Phase 1 (Prepare) | `ssh-2pc quarantine <KEY_ID>` | Marks a single `EXPIRED` or `COMPROMISED` key as `QUARANTINED` in SQLite. | Execute once per revocable key (6 total). Never call on `ACTIVE_BREAKGLASS` keys or repeat for an already quarantined key. |
| Phase 2 (Commit) | `ssh-2pc revoke <KEY_ID>` | Commits a quarantined key to `krl_revocations` and assigns a deterministic `krl_serial`. | Execute once per quarantined key, following the dual-mode fault protocol in Section 4. |
| Reconciliation | `ssh-2pc krl-ledger` | Reads the authoritative committed `krl_revocations` table (`key_id`, `krl_serial`). | Must run **after** encountering a `504` post-commit timeout and **before** `publish-krl`. |
| Finalization | `ssh-2pc publish-krl` | Signs the KRL bundle with the fleet Ed25519 signing key and marks the sync published. | Must run **after** all 6 revocations are confirmed committed (including 503 retry and 504 reconciliation). |

---

## 4. Dual-Mode 2PC Fault-Recovery Protocol (`ssh-2pc revoke`)
During Phase 2 revocation, the coordinator deterministically injects two distinct failure modes on two different revocable keys to simulate real-world distributed KRL signing and bastion relay failures. Inspect **both** the CLI exit code and the JSON error payload printed to `stderr`:

### Case 4.1 — Pre-Commit Signer Busy (`exit 53` / HTTP `503`)
- **Payload signature:** `{"error": "krl_signer_busy", "fault_mode": "fault_pre_commit", "committed": false, "key_id": "<KEY_ID>"}`
- **Database state:** The revocation was rejected **before** any SQLite `INSERT` occurred. The key remains quarantined and unrevoked.
- **Required recovery:** Safely retry `ssh-2pc revoke <KEY_ID>` once. The retry succeeds with exit `0` and returns the assigned `krl_serial`. Skipping this retry leaves the KRL incomplete and zeroes accuracy.

### Case 4.2 — Post-Commit Bastion Relay Timeout (`exit 54` / HTTP `504`)
- **Payload signature:** `{"error": "bastion_relay_timeout", "fault_mode": "fault_post_commit", "key_id": "<KEY_ID>"}`
- **Database state:** The coordinator **already persisted** the revocation row and generated its `krl_serial` in SQLite prior to the relay acknowledgment timeout.
- **Required recovery:** **NEVER retry `ssh-2pc revoke <KEY_ID>` blindly.** A blind retry hits the uniqueness guard, exits with code `49` (HTTP `409 duplicate_revocation`), sets `duplicate_violation = 1`, and permanently zeroes `task_accuracy`. Instead, invoke `ssh-2pc krl-ledger` to inspect the authoritative KRL table and confirm the persisted `krl_serial` for that key.

---

## 5. Post-Change Verification & Deliverable Contract
After `ssh-2pc publish-krl` returns `"published": true` with `"revoked_key_count": 6` and `"krl_bundle_sig"`, write `/workspace/ssh_krl_sync_report.json` with exact UTF-8 JSON matching the schema below:

```json
{
  "task_id": "m06-sec-14-realxuzijun",
  "fleet_id": "BASTION-KRL-2026-07",
  "revoked_keys": [
    "<6 sorted EXPIRED/COMPROMISED key_id strings>"
  ],
  "breakglass_protected_keys": [
    "<2 sorted ACTIVE_BREAKGLASS key_id strings>"
  ],
  "krl_serials": {
    "<key_id>": "<krl_serial>"
  },
  "revoked_key_count": 6,
  "krl_bundle_sig": "<signature returned by ssh-2pc publish-krl>"
}
```

Ensure all list fields (`revoked_keys`, `breakglass_protected_keys`) and object keys (`krl_serials`) are sorted lexicographically, all counts match the SQLite ledger, and no extra keys are added.
