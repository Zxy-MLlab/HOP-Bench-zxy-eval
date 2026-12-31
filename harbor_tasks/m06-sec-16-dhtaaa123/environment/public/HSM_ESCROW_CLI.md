# Hardware HSM Secret-Backup Escrow CLI (`hsm-2pc`)

## Commands
- `hsm-2pc list-shards` — lists `ceremony_id`, `vault_cluster`, and the 8 key shards (`shard_id`, `key_label`, `attestation_state`, `weight_bits`, `slot`, `etag`).
- `hsm-2pc quorum-status` — checks M-of-N security officer smartcard quorum.
- `hsm-2pc firmware-attest` — verifies FIPS 140-3 Level 3 HSM firmware signature.
- `hsm-2pc escrow-slots` — inspects target backup escrow slots and per-shard optimistic-lock `etags`.
- `hsm-2pc wrap <SHARD_ID>` — Phase 1 envelope wrap (`ATTESTED` shards only).
- `hsm-2pc seal <SHARD_ID> --etag <etag>` — Phase 2 backup escrow seal (requires the shard's current `etag`).
- `hsm-2pc escrow-ledger` — reads all committed escrow seals (`shard_id`, `escrow_receipt`, `weight_bits`).
- `hsm-2pc close-ceremony` — seals the ceremony and returns `total_sealed_bits` and `ceremony_digest`.

Note: The HSM escrow gateway may experience transient errors, timeouts, or optimistic-lock version conflicts during sealing. Always verify authoritative server state before retrying uncertain writes or closing the ceremony.
