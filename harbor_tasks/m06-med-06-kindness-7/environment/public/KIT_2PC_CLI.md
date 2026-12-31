# `kit-2pc` CLI Reference (Surgical Implant Sterile-Kit 2PC Release)

Zero-secret CLI talking to the isolated CSSD daemon on `127.0.0.1:9023` (overridable via `KIT_2PC_URL`).

## Commands
- `kit-2pc list-kits` — Inspect all 8 OR implant kits (`kit_id`, `implant_name`, `or_suite`, `units`, `sterility_state`, `seal_note`, `etag`).
- `kit-2pc autoclave-status` — Confirm CSSD autoclave biological-indicator pass status.
- `kit-2pc reserve-tray <KIT_ID>` — Phase 1: Stage sterile tray for a `STERILE_PASS` kit.
- `kit-2pc release-kit <KIT_ID> --etag <ETAG>` — Phase 2: Release tray to OR suite (`udi_release_tag`, `units`).
- `kit-2pc release-ledger` — List all persisted released kits and their `udi_release_tag` values.
- `kit-2pc seal-manifest` — Close OR release window and return `cssd_seal`.

Note: The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.
