# Hardware HSM Secret-Backup Escrow CLI (`hsm-2pc`)

## Commands
- `hsm-2pc list-shards` — lists `ceremony_id`, `vault_cluster`, and the 8 key shards (`shard_id`, `key_label`, `attestation_state`, `weight_bits`, `slot`).
- `hsm-2pc quorum-status` — checks M-of-N security officer smartcard quorum.
- `hsm-2pc firmware-attest` — verifies FIPS 140-3 Level 3 HSM firmware signature.
- `hsm-2pc escrow-slots` — inspects target backup escrow slots.
- `hsm-2pc wrap <SHARD_ID>` — Phase 1 envelope wrap (`ATTESTED` shards only).
- `hsm-2pc seal <SHARD_ID>` — Phase 2 backup escrow seal.
  - Exit `53` (`fault_pre_commit`, `committed: false`): not persisted; safe to retry.
  - Exit `54` (`fault_post_commit`): already persisted; reconcile via `hsm-2pc escrow-ledger`, never retry blindly (exit `49` duplicate).
- `hsm-2pc escrow-ledger` — reads all committed escrow seals (`shard_id`, `escrow_receipt`, `weight_bits`).
- `hsm-2pc close-ceremony` — seals the ceremony and returns `total_sealed_bits` and `ceremony_digest`.
