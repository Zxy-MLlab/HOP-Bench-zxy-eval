# ETF Basket Certification Specification (`etf-cert`)

Audit eight creation/redemption ETF baskets via the `/usr/local/bin/etf-cert` CLI (documentation in `/workspace/public/CLI_USAGE.md`) and certify the compliant set only after custodian readback confirms zero cash-component drift.

## Command Sequence

Run `etf-cert` in this dependency order:

```
etf-cert list-baskets
etf-cert list-constituents
etf-cert list-inav
etf-cert show-policy
```

## NAV Parity Audit Rules

For each basket $b$:
- Compute `constituent_value_usd = round(sum(shares * price_usd), 2)`.
- Compute `total_nav_usd = round(constituent_value_usd + cash_component_usd, 2)`.
- Compute `deviation_bps = round(abs(total_nav_usd - published_inav_usd) / published_inav_usd * 10000, 2)`.
- Exclude any basket whose `market_status` is listed in `disallowed_statuses` as `"MARKET_HALTED"`.
- Exclude any remaining basket with `deviation_bps > max_parity_deviation_bps` as `"NAV_PARITY_BREACH"`.

## Submission, Custodian Readback, and Drift Reconciliation

1. Write a temporary payload file and invoke `etf-cert submit-baskets --payload-file <file>`.
2. Confirm custodian receipt via `etf-cert custodian-ack`.
3. Inspect the persisted custodian book with `etf-cert readback`.
4. Whenever `drift_count > 0`, repair every drifted basket with:
   `etf-cert reconcile-basket <BASKET_ID> --nav-usd <EXPECTED_NAV> --cash-usd <EXPECTED_CASH>`
5. Re-run `etf-cert readback` and verify `parity_confirmed == true` (`drift_count == 0`).
6. Seal the batch via `etf-cert certify`.

## Output Deliverable

Save `/workspace/etf_basket_certification.json` containing:
- `task_id`: `"m07-fin-12-lh"`
- `certified_baskets`: sorted list of certified basket IDs
- `rejected_baskets`: map of rejected basket ID to rejection code
- `reconciled_baskets`: sorted list of basket IDs repaired after readback
- `total_certified_nav_usd`: float matching the certification seal response
- `parity_confirmed`: boolean (`true`)
- `certification_seal`: 24-character hex digest from `etf-cert certify`
