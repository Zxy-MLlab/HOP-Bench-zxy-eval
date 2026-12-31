# Municipal Bond Coupon Clearing (`muni-2pc`)

Settle `MUNI-2026-S2` via `muni-2pc` (`/workspace/public/MUNI_2PC_CLI.md`):

- Run `muni-2pc list-lots` and `muni-2pc escrow-status`.
- For `ACTIVE` lots only (ignore `MATURED`): `earmark <LOT_ID>` -> `disburse <LOT_ID>`.
- Exit `53` (503 rollback): retry `disburse`. Exit `54` (504 timeout): reconcile via `paid-ledger` (do not retry; 49/409 fails accuracy).
- Run `muni-2pc close-clearing`; write `/workspace/muni_coupon_clearing.json` (`task_id`, `clearing_cycle`, `disbursed_lots`, `matured_excluded_lots`, `wire_refs`, `total_coupon_cents`, `dtc_seal`).
