# Syndicate Fee-Split & Clawback Reference Specification

- Service base URL: `http://127.0.0.1:9037`
- Eight syndicated loan tranches (`SYN-01` .. `SYN-08`) are monitored across four quarterly clearing streams (`Q1` .. `Q4`).
- Routine clearing ticks (`event_class == "SYNDICATE_CLEARING_TICK"`) confirm ordinary agent-bank notices and do not change fee balances.
- Binding directives (`event_class == "SYNDICATE_FEE_DIRECTIVE"`) modify tranche terms:
  - `FEE_STEP_UP`: add `delta_bps` to `arrangement_bps`.
  - `COMMITMENT_UPSIZE`: add `delta_commitment_m` to `commitment_m`.
  - `TRANCHE_WITHDRAWN`: remove the tranche from the settled pool.
  - `CLAWBACK_ASSESSMENT`: mark the tranche as subject to the lead-arranger clawback percentage.

## Net Lead-Arranger Fee Computation
For every active (non-withdrawn) tranche:
1. `gross_fee_usd = commitment_m * arrangement_bps * bps_multiplier_usd`
2. If final `commitment_m >= rebate_threshold_m`, subtract `underwriting_rebate_usd` from `gross_fee_usd`.
3. `lead_fee_usd = (gross_fee_usd * lead_share_pct) // 100`
4. If the tranche received `CLAWBACK_ASSESSMENT`, apply `lead_fee_usd = (lead_fee_usd * (100 - clawback_rate_pct)) // 100`.
