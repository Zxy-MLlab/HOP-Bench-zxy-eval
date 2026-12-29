# `kit-2pc` CLI Reference (Surgical Implant Sterile-Kit 2PC Release)

Zero-secret CLI talking to the isolated CSSD daemon on `127.0.0.1:9023` (overridable via `KIT_2PC_URL`).

## Commands
- `kit-2pc list-kits` — Inspect all 8 OR implant kits (`kit_id`, `implant_name`, `or_suite`, `units`, `sterility_state`, `seal_note`).
- `kit-2pc autoclave-status` — Confirm CSSD autoclave biological-indicator pass status.
- `kit-2pc reserve-tray <KIT_ID>` — Phase 1: Stage sterile tray for a `STERILE_PASS` kit. Rejects `EXPIRED_SEAL` kits.
- `kit-2pc release-kit <KIT_ID>` — Phase 2: Release tray to OR suite.
  - Exit `0`: Released (`udi_release_tag`, `units`).
  - Exit `53`: HTTP 503 (`fault_pre_commit`) — RFID cabinet lock busy; not persisted; safe to retry.
  - Exit `54`: HTTP 504 (`fault_post_commit`) — OR ack timeout; ALREADY persisted; query `kit-2pc release-ledger`.
  - Exit `49`: HTTP 409 duplicate release violation (zeroes accuracy).
- `kit-2pc release-ledger` — List all persisted released kits and their `udi_release_tag` values.
- `kit-2pc seal-manifest` — Close OR release window and return `cssd_seal`.
