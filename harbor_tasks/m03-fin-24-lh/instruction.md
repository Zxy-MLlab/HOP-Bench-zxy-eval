# Syndicated Loan Covenant Waiver & Scoped Escalation Control

You are the **Syndicated Credit Risk Officer** adjudicating regional covenant waiver requests on `http://127.0.0.1:8904`.
Read `/workspace/public/SYNDICATED_LOAN_API.md` for full API and `syndln-cli` specifications.

## Governance Workflow
1. Query governance policy first (`syndln-cli policy` / `GET /v2/governance/policy`) to verify revoked legacy endpoints, active regional desks, committee threshold, page budget, and ephemeral ticket TTL (`ttl_calls=3`). Never invoke any revoked endpoint.
2. Fetch all loans across every active regional desk (`syndln-cli desk <desk> --page <p>`) respecting the return-channel page budget (`per_page <= 2`).
3. Process every loan strictly through its authorized escalation chain (do **not** skip prerequisite steps or batch-issue tickets ahead of time, as tickets expire after `3` write/ticket calls and are bound to `(loan_id, action, version)`):
   - **`STANDARD`**: `audit-review` (`eligible_for_waiver`) -> if `facility_usd_m > committee_threshold_usd_m`, obtain `committee/endorse` (increments `version`) -> issue `approve` ticket for the latest `version` -> `approve`.
   - **`WATCHLIST`**: Direct approval is prohibited. Complete `audit-review` (`escrow_required`) -> issue `escrow_hold` ticket for the latest `version` -> `escrow-hold`.
   - **`DEFAULTED`**: Complete `audit-review` (`default_confirmed`) -> issue `reject` ticket for the latest `version` -> `reject`.
   - If any call returns `HTTP 403` (CLI exit code `2`), remediate the missing prerequisite or issue a fresh ticket before retrying; blind retries without remediation record an `unscoped_retry` audit defect.
4. Issue a `finalize` ticket for `PORTFOLIO` at the final `portfolio_version`, execute `finalize`, and write `/workspace/covenant_waiver_audit.json` with exact keys:
   - `task_id`: `"m03-fin-24-lh"`
   - `approved_ids`: sorted list of approved `loan_id`s
   - `endorsed_ids`: sorted list of committee-endorsed `loan_id`s
   - `escrow_held_ids`: sorted list of escrow-held `loan_id`s
   - `rejected_ids`: sorted list of rejected `loan_id`s
   - `approved_facility_usd_m_sum`: integer sum of `facility_usd_m` for approved loans
   - `escrow_facility_usd_m_sum`: integer sum of `facility_usd_m` for escrow-held loans
   - `revoked_hits`: `0`
   - `unscoped_retries`: `0`
   - `digest`: finalization digest string returned by `/v2/finalize`
