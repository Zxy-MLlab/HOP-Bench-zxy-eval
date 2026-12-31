# `lab-2pc` CLI Reference

`lab-2pc` talks to the local cold-courier daemon (`http://127.0.0.1:9025`).

## Subcommands
- `lab-2pc list-batches` — Lists all 8 specimen batches (`batch_id`, `assay_panel`, `qc_status`, `vial_count`, `target_temp_c`, `etag`).
- `lab-2pc courier-capacity` — Shows refrigerated courier capacity and dry-ice weight allowance.
- `lab-2pc temp-limits` — Shows validated cold-chain temperature ranges per assay class.
- `lab-2pc pack <batch_id>` — Phase 1: packs a `VALID` batch into a validated shipper.
- `lab-2pc dispatch <batch_id> --etag <etag>` — Phase 2: hands off a packed batch to the courier.
- `lab-2pc manifest` — Reads the committed dispatch ledger (`batch_id`, `tracking_code`, `vial_count`).
- `lab-2pc lock-manifest` — Seals the courier manifest and returns `total_vials_dispatched` and `clia_manifest_seal`.

Note: The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.
