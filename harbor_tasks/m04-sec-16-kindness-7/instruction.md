# CRYPTOGRAPHIC CUSTODY MEMO: HSM KEY-USAGE QUOTA ARCHIVE

**TO:** Hardware Security Custodian | **FROM:** FIPS-140-3 Governance Board
**CLI:** `/usr/local/bin/hsm-stream` (see `/workspace/public/HSM_CLI_MANUAL.md`)
**DELIVERABLE:** `/workspace/hsm_quota_archive.json`

## Custody Mandate
Reconcile key-usage quotas across eight HSM partitions (`HSM-01`..`HSM-08`) over four streamed PKCS#11 audit cycles (`C1`, `C2`, `C3`, `C4`). Each cycle stream embeds one binding `HSM_QUOTA_DIRECTIVE`. Direct access to `/opt/hsm_stream` or `/var/lib/hsm_stream` is restricted to root.

## Required Sequence (Q&A)
- **Baseline:** Run `hsm-stream partitions` to load `exportable_surcharge`, `cycles`, and all 8 baseline partitions (`active_keys`, `tier_multiplier`, `exportable_keys`).
- **Cycles (`C1 -> C2 -> C3 -> C4`):** For each cycle `Cx` strictly in order:
  1. Run `hsm-stream stream-cycle <Cx>` and find the `ops` entry with `tag == "HSM_QUOTA_DIRECTIVE"`.
  2. Immediately run `hsm-stream confirm-cycle <Cx> --directive-id <directive_id>` before streaming the next cycle.
  3. Update target `partition_id`:
     * `ROTATE_PRUNE_KEYS`: `active_keys += delta_keys`
     * `MARK_EXPORTABLE`: `exportable_keys += delta_exportable`
     * `UPGRADE_TIER`: `tier_multiplier += delta_tier`
     * `ZEROIZE_PARTITION`: add to `zeroized_partitions` and exclude from active totals
- **Scoring & Commit:** For each active partition, `quota_units = active_keys * tier_multiplier + exportable_keys * exportable_surcharge`. Sum to `total_quota_units`, then run:
  1. `hsm-stream audit-quotas --total <total_quota_units>`
  2. `hsm-stream check-compliance --active <sorted_active_csv> --zeroized <sorted_zeroized_csv>`
  3. `hsm-stream archive-seal --total <total_quota_units>` (capture `archive_seal`)
- **Output:** Write `/workspace/hsm_quota_archive.json` with keys `task_id` (`"m04-sec-16-kindness-7"`), `active_partitions`, `zeroized_partitions`, `quota_units_by_partition`, `total_quota_units`, and `archive_seal`.
