# `drip-2pc` CLI Reference

- `drip-2pc list-holders` — list all 8 shareholder accounts (`ELIGIBLE` or `TAX_HOLD`).
- `drip-2pc quote-nav` — fetch locked reinvestment NAV (`ticker: "ACME"`, `nav_usd: 50.0`).
- `drip-2pc stage <ACCOUNT_ID>` — Phase 1: stage an `ELIGIBLE` account for reinvestment.
- `drip-2pc allocate <ACCOUNT_ID>` — Phase 2: commit fractional share allocation.
  - Exit `53` (HTTP `503`, `fault_pre_commit`): rolled back before persistence; safe to retry.
  - Exit `54` (HTTP `504`, `fault_post_commit`): receipt dropped after persistence; run `drip-2pc ledger` to reconcile instead of retrying (blind retry returns exit `49` / HTTP `409`).
- `drip-2pc ledger` — list committed share allocations.
- `drip-2pc finalize` — close the DRIP cycle and return `attestation`.
