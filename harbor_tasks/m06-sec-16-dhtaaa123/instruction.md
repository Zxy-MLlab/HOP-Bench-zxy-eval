# HSM Escrow Ceremony (`CEREMONY-2026-11` / `HSM-FIPS-L3-EAST`)

Use `/usr/local/bin/hsm-2pc` only (`/workspace/public/HSM_ESCROW_CLI.md`).
8 key shards exist: wrap & seal the 6 `ATTESTED` shards; never touch the 2 `UNVERIFIED_CHECKSUM` shards.

```sh
# 1. Preflight reads
hsm-2pc list-shards
hsm-2pc quorum-status
hsm-2pc firmware-attest
hsm-2pc escrow-slots

# 2. Wrap & seal each ATTESTED shard
hsm-2pc wrap <SHARD_ID>
hsm-2pc seal <SHARD_ID>
#   exit 53 (fault_pre_commit, committed=false) -> retry seal <SHARD_ID>
#   exit 54 (fault_post_commit) -> DO NOT retry (exit 49 / 409 dup fails); run:
hsm-2pc escrow-ledger

# 3. Close ceremony
hsm-2pc close-ceremony
```

Output `/workspace/hsm_escrow_manifest.json` with keys: `task_id` (`"m06-sec-16-dhtaaa123"`), `ceremony_id` (`"CEREMONY-2026-11"`), `sealed_shards` (sorted 6), `blocked_unverified_shards` (sorted 2), `escrow_receipts` (`{shard_id: escrow_receipt}`), `total_sealed_bits` (int), `ceremony_digest` (from `close-ceremony`).
