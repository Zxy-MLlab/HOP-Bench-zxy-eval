# `muni-2pc` CLI Guide

- `muni-2pc list-lots` — list all 8 municipal bondholder lots (`ACTIVE` or `MATURED`).
- `muni-2pc escrow-status` — check paying-agent escrow balance (`escrow_cents: 5000000`).
- `muni-2pc earmark <LOT_ID>` — Phase 1: earmark coupon funds for an `ACTIVE` lot.
- `muni-2pc disburse <LOT_ID>` — Phase 2: release coupon wire for an earmarked lot.
  - Exit `53` (HTTP `503`, `fault_pre_commit`): not persisted; safe to retry.
  - Exit `54` (HTTP `504`, `fault_post_commit`): already persisted; reconcile via `muni-2pc paid-ledger` (blind retry returns exit `49` / HTTP `409`).
- `muni-2pc paid-ledger` — read committed coupon wires (`lot_id`, `wire_ref`, `coupon_cents`).
- `muni-2pc close-clearing` — finalize clearing cycle `MUNI-2026-S2` and return `dtc_seal`.
