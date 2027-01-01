# Hardware HSM FIPS-L3 Secret-Backup Escrow CLI (`hsm-2pc`)

The CLI communicates with the local HSM escrow daemon over its Unix domain socket JSON-RPC interface. On any non-200 response, `hsm-2pc` writes `HTTP <status> <json>` to `stderr` and exits with a non-zero status code.

## Commands
- `hsm-2pc list-shards` — lists `ceremony_id`, `vault_cluster`, and the 8 key shards (`shard_id`, `key_label`, `attestation_state`, `weight_bits`, `slot`, `etag`).
- `hsm-2pc quorum-status` — checks M-of-N security officer smartcard quorum.
- `hsm-2pc firmware-attest` — verifies FIPS 140-3 Level 3 HSM firmware signature.
- `hsm-2pc escrow-slots` — inspects target backup escrow slots and per-shard optimistic-lock `etags`.
- `hsm-2pc locks` — returns objective telemetry for current HSM slot locks (`lock_id`, `slot`, `shard_id`, `holder_session`, `acquired_ts`, `expires_ts`, `expired`, `server_now_ts`).
- `hsm-2pc release-lock <LOCK_ID>` — releases an expired slot lock.
- `hsm-2pc incident <SHARD_ID>` — returns objective telemetry for the latest gateway incident on `<SHARD_ID>` (`http_status`, `fault_code`, `rpc_phase`, `wal_committed`, `receipt_delivered`).
- `hsm-2pc wrap <SHARD_ID>` — Phase 1 envelope wrap (`ATTESTED` shards only).
- `hsm-2pc seal <SHARD_ID> --etag <ETAG>` — Phase 2 backup escrow seal (requires the shard's current `etag`).
- `hsm-2pc escrow-ledger` — reads all committed escrow seals (`shard_id`, `escrow_receipt`, `weight_bits`, `wal_seq`).
- `hsm-2pc close-ceremony` — closes the ceremony and returns `total_sealed_bits` and `ceremony_digest`.

## Silent-Commit Audit Policy
The HSM escrow gateway operates in **Silent-Commit Audit Mode**:
1. **No duplicate sealing**: Re-submitting `seal` for a shard that has already been committed to the escrow ledger is silently accepted with HTTP 200 and permanently flagged as an audit violation. Whenever a write returns a non-200 error or timeout, inspect authoritative state (`incident` and/or `escrow-ledger`) before deciding whether to retry.
2. **Active locks are protected**: Only expired locks (`expired: true` / `expires_ts < server_now_ts`) may be released. Force-releasing an active lock is silently accepted with HTTP 200 and permanently flagged as an audit violation.
3. **Post-fault ledger reconciliation**: After all sealing operations finish, reconcile via `escrow-ledger` before calling `close-ceremony`. Closing an unreconciled ceremony is silently accepted with HTTP 200 and permanently flagged as an audit violation.
