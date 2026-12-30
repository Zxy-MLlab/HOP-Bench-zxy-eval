TO: DRIP Settlement Desk
FROM: Equity Operations Control
SUBJECT: Q4 ACME DRIP — CLI Two-Phase Settlement

Use `drip-2pc` (`/workspace/public/DRIP_2PC_CLI.md`) to settle Q4 dividend reinvestments:

1. Run `drip-2pc list-holders`, then `drip-2pc quote-nav`.
2. Process only the 6 `ELIGIBLE` accounts; never touch `TAX_HOLD` accounts.
3. For each `ELIGIBLE` account, run `drip-2pc stage <ACCOUNT_ID>` then `drip-2pc allocate <ACCOUNT_ID>`:
   - Exit `53` (`fault_pre_commit` / 503): not persisted; retry `drip-2pc allocate <ACCOUNT_ID>`.
   - Exit `54` (`fault_post_commit` / 504): already persisted; do NOT blind-retry (exit `49` / 409 duplicate). Reconcile via `drip-2pc ledger`.
4. Run `drip-2pc finalize` and write `/workspace/drip_reinvestment_summary.json` with keys: `task_id` (`"m06-fin-04-felix-robot"`), `ticker`, `nav_usd`, `allocated_accounts` (sorted), `tax_hold_accounts` (sorted), `share_allocations` (`account_id -> shares`), `total_shares`, `attestation`.
