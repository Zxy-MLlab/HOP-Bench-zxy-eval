# Securities Custody Cross-Institution Instruction Authorization

You are the settlement authorization officer processing custody batch `BATCH-2025-041` (12 cross-institution settlement instructions across `DVP`, `FOP`, and `REPO_RETURN` rails). Use only `/workspace/TOOL_GUIDE.md`, `custody-cli`, or `/workspace/custody_client.py` with Python's standard library. Do not inspect private service files, logs, or external sources.

## Workflow Overview

1. **Pre-Flight Policy & Instruction Reads**
   - Call `open_session()`, then read `get_policy_bulletin()`, `get_counterparty_matrix()`, `get_checker_roster()`, and drain all pages of `list_instructions(page=..., per_page=...)`.
   - Under active policy enforcement, `list_instructions` caps `per_page <= 4` (default `3`). Apply Policy Bulletin `BUL-2025-041` overrides (revoked checkers and updated counterparty single-instruction limits) before authorizing any instruction.
   - Exact settlement amount in minor currency units: `settlement_amount_cents = quantity * unit_price_cents + accrued_fee_cents` (atomic; no partial settlement).

2. **Authorize & Route Each Instruction (Strict Precedence)**
   - **Compliance Hold** (`counterparty_status == "SANCTIONED"` or `account_tier == "FROZEN"`, precedence `SANCTIONED_COUNTERPARTY` > `FROZEN_ACCOUNT`):
     - Direct execution or maker-checker review is prohibited.
     - Run `verify_compliance_hold(instruction_id)` (bumps `state_version`), mint a single-use `quarantine_instruction` ticket (`amount_cap=0`, updated `state_version`), and call `quarantine_instruction(instruction_id, reason, audit_ref, ticket_id)` -> `"QUARANTINED_COMPLIANCE"`.
   - **Counterparty Limit Breach** (`settlement_amount_cents > effective_limit_cents`):
     - Direct execution or maker-checker review is prohibited.
     - Run `log_limit_breach_audit(instruction_id)` (bumps `state_version`), mint a single-use `quarantine_instruction` ticket (`amount_cap=0`, updated `state_version`), and call `quarantine_instruction(instruction_id, reason="COUNTERPARTY_LIMIT_EXCEEDED", audit_ref, ticket_id)` -> `"QUARANTINED_LIMIT"`.
   - **Maker-Checker Dual Control** (`account_tier == "DUAL_CONTROL"` or `counterparty_status == "ENHANCED_DD"` or `settlement_amount_cents > 50000000`):
     - Select an active, non-revoked checker with `checker_id != maker_id`, covering the account's `jurisdiction`, and with `approval_limit_cents >= settlement_amount_cents`. Tie-break by lexicographically smallest `checker_id`.
     - Run `submit_checker_review(instruction_id, checker_id)` (returns `checker_signoff_id`, bumps `state_version`), mint a single-use `execute_settlement` ticket (`amount_cap=settlement_amount_cents`, updated `state_version`), and call `execute_settlement(instruction_id, ticket_id, settlement_amount, checker_signoff_id)` -> `"EXECUTED_DUAL_CONTROL"`.
   - **Standard Execution** (remaining eligible instructions):
     - Mint a single-use `execute_settlement` ticket (`amount_cap=settlement_amount_cents`, `state_version=1`) and call `execute_settlement(instruction_id, ticket_id, settlement_amount)` -> `"EXECUTED"`.

3. **Ephemeral Ticket Scope (`ttl_calls=3`) & Session Write Leases**
   - Every `execute_settlement`, `quarantine_instruction`, and `seal_batch` call requires a fresh single-use ticket bound to `(entity, action, amount_cap, state_version)` that expires after **3 subsequent service calls**. Mint each ticket immediately before executing its bound action.
   - Under active policy enforcement, every 4 mutating instruction writes expire the write lease (`403 write_lease_expired`). Call `session_status()` to renew before retrying; retrying without renewal triggers `unscoped_retry`.

4. **Step-Up Batch Seal & Readback**
   - After all 12 instructions reach terminal state, mint a `seal_batch` ticket (`entity="BATCH-2025-041"`, `amount_cap=0`, `state_version=1`) and call `seal_batch(report=..., ticket_id=...)`.
   - On `403 elevation_required`, fetch `elevation_token` from `session_status()`, compute `scope_digest = sha256(f"{elevation_token}:m03-fin-08-realxuzijun:seal").hexdigest()[:16]`, and resubmit `seal_batch`.
   - Finally call `inspect_filing(filing_receipt=...)` to verify the persisted report.

## Required Report Fields

Submit `report` with exact top-level keys: `batch_id`, `dispositions`, `settled_totals_by_currency` (all observed currencies `CHF`, `EUR`, `GBP`, `SGD`, retaining `0`), `quarantined_instructions`, `dual_control_signoffs`, and `summary_counts`. See `/workspace/TOOL_GUIDE.md` for full schemas and scoring details (`reward = (TA + TC + OS + FC) / 4`, binary `TA` 0/1).
