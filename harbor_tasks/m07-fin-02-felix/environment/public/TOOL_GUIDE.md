# Prime Brokerage margin reconciliation tools

Full schemas in `tool_contract.json`. CLI `hop call TOOL '{"key":"value"}'` or register `python3 /workspace/public/mcp_stdio.py` as stdio tools in a supporting Harness.

- `list_margin_accounts(page)` returns actual mapping and pagination.
- `batch_query_margin_system(subsystem, entity_ids)` returns current per-entity response IDs and states, including notices.
- `submit_async_margin_query` and `poll_async_margin_results` handle designated collateral in-flight responses. Each `poll_async_margin_results({})` advances queued/in-flight jobs by one step: an initial `TIMEOUT_IN_FLIGHT` requires re-calling `submit_async_margin_query` before polling again; after the fresh v2 `OK` arrives, poll once more to drain any remaining late v1 snapshot until `pending_in_flight == 0`. Do not poll repeatedly when `pending_in_flight == 0` or while awaiting a re-submit. Always pass the exact parameter names and types defined in `tool_contract.json`.
- `commit_margin_reconciliation(decisions,expected_revision)` saves a versioned draft with per-source response provenance. Read the returned revision.
- `verify_committed_margin_ledger()` returns actual rows, issues, and revision/digest. A final source notice can invalidate the readback and require recommit.
- `submit_margin_reconciliation_report(ledger_revision,verification_digest,report)` publishes only the currently valid verified draft and matching report. A rejected attempt does not release data.
- `read_published_margin_report()` reads the immutable published result and receipt. The formal result is the ledger and report, not a tool acknowledgement.

The M07 business rules and report fields are in the task instruction and tool schema. Native Harness completion or delegation protocols are independently observed when configured; ordinary CLI remains a valid business path.
