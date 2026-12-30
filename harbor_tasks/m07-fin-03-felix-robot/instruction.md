# OPS-REPO-8989: Tri-Party Repo Collateral Sign-Off

Host: `http://127.0.0.1:8989` | Guide: `/workspace/public/REPO_CLEARING_GUIDE.md`

| Step | Action | Endpoint |
| --- | --- | --- |
| 1 | Pull 8 trades, prices, haircuts, eligibility | `GET /api/repo/trades`, `/api/repo/collateral/prices`, `/api/repo/haircuts`, `/api/repo/eligibility` |
| 2 | Compute coverage & filter exclusions | `POST /api/repo/allocate` |
| 3 | Poll async clearing settlement | `GET /api/repo/clearing/status` |
| 4 | Read back clearing ledger & fix stale echoes | `GET /api/repo/clearing/readback`, `POST /api/repo/allocate/amend` |
| 5 | Confirm `all_matched: true` (`mismatch_count: 0`) | `GET /api/repo/clearing/readback` |
| 6 | Seal sign-off & write attestation JSON | `POST /api/repo/seal` -> `/workspace/repo_collateral_attestation.json` |

## Formulas & Exclusion Priority
- `interest = round(cash_principal_usd * (repo_rate_bps / 10000) * (term_days / 360), 2)`
- `required = round(cash_principal_usd + interest, 2)`
- `adj_val = round(collateral_qty * unit_price_usd * (1 - haircut), 2)`
- Exclude in order: `RESTRICTED_COUNTERPARTY` -> `INELIGIBLE_ASSET_CLASS` -> `COLLATERAL_DEFICIT` (`adj_val < required`).

## Payloads & Deliverable
- Allocate: `{"allocations": [{"trade_id": "...", "haircut_adjusted_value_usd": 0.0}], "excluded_trades": {"...": "..."}}`
- Amend stale echo: `{"trade_id": "...", "haircut_adjusted_value_usd": 0.0, "reason": "STALE_HAIRCUT_ECHO"}`
- Save `/workspace/repo_collateral_attestation.json` with keys: `task_id` (`"m07-fin-03-felix-robot"`), `eligible_trades` (sorted), `excluded_trades`, `amended_trades` (sorted), `verified_total_collateral_usd`, `readback_verified` (`true`), `attestation_seal`.
