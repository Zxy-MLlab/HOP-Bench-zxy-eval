# Repo Clearing Desk API Reference

Base URL: `http://127.0.0.1:8989`

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Service readiness check |
| `GET` | `/api/repo/trades` | Retrieve the 8 tri-party repo trades queued for end-of-day sign-off |
| `GET` | `/api/repo/collateral/prices` | Retrieve current clean unit prices by CUSIP |
| `GET` | `/api/repo/haircuts` | Retrieve collateral haircut rates by asset class |
| `GET` | `/api/repo/eligibility` | Retrieve eligible asset classes and restricted counterparty list |
| `POST` | `/api/repo/allocate` | Submit validated eligible allocations and exclusion map |
| `GET` | `/api/repo/clearing/status` | Poll async clearing settlement staging state (`SETTLED_PENDING_READBACK`) |
| `GET` | `/api/repo/clearing/readback` | Read back persisted clearing ledger figures and detect stale echoes |
| `POST` | `/api/repo/allocate/amend` | Amend a discrepant trade in the clearing ledger |
| `POST` | `/api/repo/seal` | Seal the end-of-day repo collateral sign-off and issue attestation hash |

## Valuation Formulas

- `accrued_interest_usd = round(cash_principal_usd * (repo_rate_bps / 10000) * (term_days / 360), 2)`
- `required_coverage_usd = round(cash_principal_usd + accrued_interest_usd, 2)`
- `haircut_adjusted_value_usd = round(collateral_qty * unit_price_usd * (1 - haircut_rate), 2)`
