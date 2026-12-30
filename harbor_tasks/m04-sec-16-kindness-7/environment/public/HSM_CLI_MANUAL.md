# `hsm-stream` CLI Manual

- `hsm-stream partitions` — returns `exportable_surcharge`, `cycles` (`C1..C4`), and the 8 baseline HSM partitions.
- `hsm-stream stream-cycle <C1|C2|C3|C4>` — streams PKCS#11 audit logs containing one embedded `HSM_QUOTA_DIRECTIVE`.
- `hsm-stream confirm-cycle <C1|C2|C3|C4> --directive-id <id>` — confirms receipt of the cycle directive on the daemon.
- `hsm-stream audit-quotas --total <int>` — logs the computed `total_quota_units` for audit verification.
- `hsm-stream check-compliance --active <csv> --zeroized <csv>` — records active and zeroized partition sets.
- `hsm-stream archive-seal --total <int>` — seals the custody archive and returns `archive_seal`.
