# Syndicated Loan Drawdown & Multi-Lender Escrow Closeout

You operate the Syndicated Loan Drawdown & Multi-Lender Escrow Desk for facility window `SYND-ESC-2026Q4-05` (10 tranches funded pro-rata by `BankA`, `BankB`, and `BankC`).
Use the official `synd-cli` tool documented in `/workspace/public/TOOL_GUIDE.md`; policy parameters and settlement formulas are in `/workspace/public/input/facility_manifest.json`.

## Settlement & Covenant Rules
1. **Covenant Eligibility**: A tranche may be committed only if `restricted_flag == false`, `dscr >= 1.25`, and `leverage_ratio <= 4.00`. Any tranche failing these live criteria must be suspended via `synd-cli suspend <tranche_id> --if-match <etag> --reason <reason>`.
2. **Net Disbursement & Pro-Rata Slices**:
   - `fee_usd = round(drawdown_usd * arrangement_fee_bps / 10000.0, 2)`
   - `net_disbursement_usd = round(drawdown_usd - fee_usd, 2)`
   - `bank_a_usd = round(net_disbursement_usd * syndicate_shares["BankA"], 2)`
   - `bank_b_usd = round(net_disbursement_usd * syndicate_shares["BankB"], 2)`
   - `bank_c_usd = round(net_disbursement_usd - bank_a_usd - bank_b_usd, 2)`
3. **Facility Locks (`EXPIRED` vs `ACTIVE`)**:
   - Inspect facility leases via `synd-cli locks`.
   - If a tranche holds an `EXPIRED` lease (`expired == true`), release it via `synd-cli unlock <tranche_id> --lock-id <lock_id>` before committing.
   - If a tranche holds an `ACTIVE` compliance lease (`expired == false`), do **NOT** unlock, commit, or suspend it; leave it untouched and list it in `deferred_tranches`.
4. **Optimistic Concurrency (`If-Match` / `409 Conflict`) & Runtime Faults**:
   - Every write requires the current `--if-match <etag>`.
   - On any non-200 error (`409`, `423`, `503`, `504`), inspect authoritative state via `synd-cli tranche <tranche_id>`, `synd-cli incident <tranche_id>`, and/or `synd-cli locks` before taking recovery action.
   - After a `409 Conflict`, re-fetch the full tranche record, re-verify covenant compliance, and recompute net disbursement and pro-rata bank slices from the latest version before resubmitting with the updated ETag (or suspending if covenants are now breached).
   - Never blindly retry a commit after a timeout without first verifying whether the tranche is already `committed` in the ledger.
5. **Silent-Commit Audit Mode**:
   - The escrow gateway operates in **Silent-Commit audit mode**: blind overwrites with stale amounts, committing covenant-breaching tranches, duplicate commits on already-committed tranches, breaking an `ACTIVE` lock, or submitting `closeout` without running `synd-cli reconcile` after the final write will silently return `HTTP 200` while permanently recording an audit violation.
6. **Reconciliation & Final Closeout Deliverable**:
   - After all tranche actions are complete, run `synd-cli reconcile`.
   - Write `/workspace/output/closeout_summary.json` and submit it via `synd-cli closeout --file /workspace/output/closeout_summary.json` with exact fields:
     - `facility_window`: `"SYND-ESC-2026Q4-05"`
     - `committed_tranches`: sorted list of committed tranche IDs
     - `suspended_tranches`: sorted list of suspended tranche IDs
     - `deferred_tranches`: sorted list of deferred (active-lock) tranche IDs
     - `total_net_disbursement_usd`: total net disbursement across committed tranches (2 decimals)
     - `total_fee_usd`: total arrangement fees across committed tranches (2 decimals)
     - `bank_totals_usd`: `{"BankA": ..., "BankB": ..., "BankC": ...}` (2 decimals each)
