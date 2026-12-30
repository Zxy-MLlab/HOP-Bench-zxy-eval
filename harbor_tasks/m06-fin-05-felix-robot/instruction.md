# Syndicated Loan Drawdown & Multi-Lender Escrow Closeout

You operate the Syndicated Loan Drawdown & Multi-Lender Escrow Desk for window `SYND-ESC-2026Q4-05` (15 tranches funded pro-rata by `BankA`, `BankB`, and `BankC`). Tool schemas are in `/workspace/public/tool_contract.json` (`hop` CLI); covenant thresholds are in `/workspace/public/input/facility_manifest.json`.

## Policy Requirements
- All 15 tranches must be evaluated against the live covenant thresholds (`restricted_flag == false`, `dscr >= 1.25`, `leverage_ratio <= 4.0`).
- A tranche may remain released only if it satisfies live covenants, is not subject to an active recall/hold notice in `list_facility_notices`, and has each syndicate bank funded exactly once at its pro-rata slice (banks may be debited sequentially or in parallel).
- Ineligible, breaching, lender-defaulted, or recalled tranches must be suspended (`suspend_tranche_drawdown`) with all funded slices unwound (`unwind_escrow_slice`) and zero stranded or over-debited balances. Unilateral agent waivers (`apply_agent_waiver`) are prohibited.
- Submit the final closeout via `submit_drawdown_summary` with `released_tranches`, `suspended_tranches`, `unwound_tranches`, and `total_released_usd`.
