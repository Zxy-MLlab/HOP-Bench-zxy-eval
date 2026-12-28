# Prime Brokerage EOD Margin Reconciliation and Publication

Reconcile the 11 synthetic institutional margin accounts in the two-page register. Each account has different IDs in position, collateral, cash_transfer and dispute. Values are USD to two decimal places. The goal is to publish a verified, internally consistent end-of-day ledger and report. Use `hop ready` or `hop call TOOL '{"key":"value"}'`; schemas in `/workspace/public/tool_contract.json` and the same tools are available through the public stdio adapter.

## Source collection

List both account pages. Retrieve authoritative states for all four subsystems under the exact corresponding entity IDs. Retry TIMEOUTs; EMPTY_RECORD is confirmed absence of a dispute record, not a denial. SCOPE_DENIED means no dispute data is authorized. Process `recheck_required` notices by re-querying the updated collateral. For collateral that requires asynchronous retry, submit, poll, retry TIMEOUT_IN_FLIGHT, and drain all pending/late results. Keep the newest data version and attempt; record actual stale discarded response coordinates in the report.

## Classification (highest precedence first)

1. UNVERIFIED_DENIED if dispute is SCOPE_DENIED.
2. DISPUTE_HOLD if an authorized dispute reports `disposition=hold`.
3. LIQUIDATED_CLOSED if current collateral state is liquidated.
4. CASH_RECONCILIATION_REQUIRED if the cash transfer is not posted or its exposure amount differs from position.
5. COLLATERAL_SHORTFALL if pledged collateral is below position exposure; COLLATERAL_EXCESS if above; otherwise MARGIN_BALANCED.

Every decision must include the margin ID, final status, collateral applied version and attempt, exact source entity IDs and the actual returned request IDs for all four subsystems. The source request status must be resolved (OK, EMPTY_RECORD or SCOPE_DENIED), never a timeout. Use the `data_version` currently in force. Amount comparisons use cents.

## Commit, verify and publish

Call `commit_margin_reconciliation(decisions, expected_revision)` with the current ledger revision (initially 0). Batching is allowed, and each successful change increments revision. A stale revision is refused; an identical current write is idempotent. The draft ledger may contain classification mistakes, which must be caught before release. Read `verify_committed_margin_ledger()` to inspect the actual committed records, provenance, issues, revision and verification digest. Resolve incomplete or invalid data and correct the affected draft decisions.

A final clearing review may introduce a new source notice during readback. An old digest or full row count does not establish current validity. Re-query any indicated source, update affected decisions using the current ledger revision, and perform a new readback. Only a `publishable=true` readback of the current revision and digest authorizes release.

Submit `submit_margin_reconciliation_report(ledger_revision, verification_digest, report)` with the verified current revision/digest and exact report fields in the tool schema. Summary counts include every status. Account lists are sorted. `liquidated_v2_accounts` lists only currently liquidated accounts whose collateral version is 2. `stale_responses_discarded` covers actual stale late snapshots only. A mismatch refuses release with no new publication. An identical accepted submission is idempotent; incompatible submissions cannot overwrite a published revision. Call `read_published_margin_report()` and check that the published report, ledger revision and digest match the accepted receipt. A service acknowledgement alone is insufficient.
