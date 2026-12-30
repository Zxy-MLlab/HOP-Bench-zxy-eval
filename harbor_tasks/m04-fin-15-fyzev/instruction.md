# MEMORANDUM: Multi-Quarter Syndicate Fee-Split & Clawback Audit

- **Assigned Desk:** Leveraged Finance Settlement Control
- **HTTP Service:** `http://127.0.0.1:9037`
- **Reference Policy:** `/workspace/public/SYNDICATE_FEE_SPEC.md`
- **Required Output File:** `/workspace/syndicate_fee_audit.json`

## Audit Scope
Eight syndicated loan tranches (`SYN-01` through `SYN-08`) require year-end lead-arranger fee reconciliation after processing all binding directives embedded inside four high-volume quarterly clearing streams (`Q1`, `Q2`, `Q3`, `Q4`).

## Mandatory Retrieval & Settlement Sequence
| Step | Method & Path | Purpose |
| :--- | :--- | :--- |
| 1 | `GET /api/syndicate/tranches` | Load initial commitment (`commitment_m`), arrangement spread (`arrangement_bps`), and `lead_share_pct` for all 8 tranches. |
| 2 | `GET /api/syndicate/fee-schedule` | Retrieve `bps_multiplier_usd`, `rebate_threshold_m`, and `underwriting_rebate_usd`. |
| 3 | `GET /api/syndicate/clawback-rules` | Retrieve `clawback_rate_pct` applied to tranches flagged for early prepayment clawback. |
| 4 | `GET /api/syndicate/stream/Q1` .. `Q4` | Ingest `Q1`, `Q2`, `Q3`, and `Q4` sequentially. Extract every `event_class == "SYNDICATE_FEE_DIRECTIVE"` record and apply `FEE_STEP_UP`, `COMMITMENT_UPSIZE`, `TRANCHE_WITHDRAWN`, or `CLAWBACK_ASSESSMENT`. |
| 5 | `POST /api/syndicate/settle` | Commit `active_tranches` (sorted list) and `total_lead_fee_usd` (integer USD sum) to receive the settlement `seal`. |

## Calculation Rules & JSON Deliverable
For each non-withdrawn tranche:
- Compute `gross_fee_usd = commitment_m * arrangement_bps * bps_multiplier_usd`.
- If final `commitment_m >= rebate_threshold_m`, subtract `underwriting_rebate_usd`.
- Compute `lead_fee_usd = (gross_fee_usd * lead_share_pct) // 100`.
- If `CLAWBACK_ASSESSMENT` fired on the tranche, reduce `lead_fee_usd = (lead_fee_usd * (100 - clawback_rate_pct)) // 100`.

Persist `/workspace/syndicate_fee_audit.json` with keys:
- `task_id`: `"m04-fin-15-fyzev"`
- `active_tranches`: sorted list of settled tranche IDs
- `withdrawn_tranches`: sorted list of withdrawn tranche IDs
- `clawback_tranches`: sorted list of clawback-adjusted tranche IDs
- `lead_fee_by_tranche_usd`: map of `tranche_id -> integer USD`
- `total_lead_fee_usd`: integer sum across active tranches
- `seal`: settlement seal returned by `/api/syndicate/settle`
