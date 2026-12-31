# CSSD Implant Kit 2PC Release (`CSSD-OR-2026-06`)

Tool: `/usr/local/bin/kit-2pc` (`/workspace/public/KIT_2PC_CLI.md`).

1. Run `kit-2pc list-kits` and `kit-2pc autoclave-status`.
2. Reserve (`kit-2pc reserve-tray <KIT_ID>`) and release (`kit-2pc release-kit <KIT_ID> --etag <ETAG>`) ONLY the 6 `STERILE_PASS` kits; leave both `EXPIRED_SEAL` kits untouched.
3. The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger (`kit-2pc release-ledger`) before closing.
4. Run `kit-2pc seal-manifest`, then write `/workspace/sterile_kit_release.json` with keys `task_id` (`"m06-med-06-kindness-7"`), `release_window`, `released_kits`, `expired_blocked_kits`, `udi_release_tags`, `total_released_units`, `cssd_seal`.
