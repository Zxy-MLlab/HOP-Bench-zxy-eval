# Syndicated Loan Escrow CLI (`hop`)

Invoke via `hop <tool_name> '<json_arguments>'`. Full schemas in `/workspace/public/tool_contract.json`.

- Discovery & Notices: `fetch_covenant_schedule`, `get_tranche_terms`, `get_escrow_slices`, `list_facility_notices`
- Funding & Unwind: `debit_lender_slice`, `unwind_escrow_slice`, `release_tranche_escrow`, `suspend_tranche_drawdown`
- Closeout: `submit_drawdown_summary`
