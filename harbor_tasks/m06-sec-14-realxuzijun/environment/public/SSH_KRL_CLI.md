# `ssh-2pc` CLI Reference

`ssh-2pc` communicates with the local SSH KRL coordinator daemon (`http://127.0.0.1:9027`).

## Commands
- `ssh-2pc list-keys` — Lists all 8 SSH host keys (`key_id`, `bastion_host`, `key_state`, `algorithm`, `fingerprint`, `etag`).
- `ssh-2pc breakglass-guard` — Lists protected `ACTIVE_BREAKGLASS` keys that must never be modified.
- `ssh-2pc bastion-health` — Checks reachability of the enterprise bastion fleet.
- `ssh-2pc quarantine <key_id>` — Phase 1: quarantines an `EXPIRED` or `COMPROMISED` key.
- `ssh-2pc revoke <key_id> --etag <etag>` — Phase 2: commits the key to the KRL ledger.
- `ssh-2pc krl-ledger` — Lists all committed KRL revocations (`key_id`, `krl_serial`).
- `ssh-2pc publish-krl` — Signs the KRL bundle and returns `revoked_key_count` and `krl_bundle_sig`.

Note: The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.
