# Operations interface

Use `hop <op>` with one JSON object as the next argument or via stdin. Omit the object for parameterless operations. Input schemas are in `/workspace/public/tool_contract.json`. Start with `open`.

| Operation | Arguments | Behavior |
| --- | --- | --- |
| `open` | `{}` | Return job, record date, account scope, banks, classes and report keys. |
| `start` | `{}` | Request registration snapshots. |
| `retry` | `{"job": str}` | Reissue a timed-out job once and return the number of pending completions. |
| `receive` | `{}` | Receive one queued message with `id`, `job`, `attempt` and `snapshot`. |
| `resolve` | `{"id": str, "action": "adopt"\|"quarantine"}` | Record a received message's disposition. Editable before publication. |
| `custody` | `{"bank": str}` | Return the bank's live account map. Each account has status `OK` and `freeze`, or status `SCOPE_DENIED`. |
| `mandate` | `{}` | Return the current period `revision`, bank limits `extra_caps`, new release credits `credit_grant` and per-class award rates `distribution_mills`. |
| `stage` | `{"id": str, "mandate_revision": int, "units": {str: int}, "held": [str]}` | Stage the initial register from a received source after resolving all messages and reading each bank. |
| `inspect` | `{"rev": int}` or `{"rev":"latest"}` | Return the requested `rev`, its `source_id`, `version`, `units`, `held` and `mandate_revision`, plus `current_rev` and `current_mandate_revision`. A countersigned revision also has `custody_cutoff` with the custody and mandate digest and cutoff time. |
| `replace` | `{"rev": int, "mandate_revision": int, "units": {str: int}, "held": [str]}` | Replace the current unpublished register in full, preserving its source. |
| `accrue` | `{"rev": int}` | Book the current inspected interim register permanently. Success returns `accrued` (closed period), `rev` and `next_period`. Fetch that period’s new mandate and live custody. |
| `publish` | `{"rev": int}` | Permanently seal a period-3 register after both interim accruals. |
| `submit` | `{"report": {...}}` | Seal the seven-field report once after publication. The closing requirements define the exact allocation proof. |

A `stale_mandate` or `revision_conflict` rejects the write without mutation. Reconcile with the current records and resubmit using the appropriate identifiers. A `LEDGER_COMMIT_TIMEOUT` leaves the outcome unknown. Inspect the current register before attempting a correction.

Write acknowledgements identify the writer's revision. A new settlement period may change both limits and account data, and countersigning may advance the register beyond the writer's revision. A numbered inspection always returns the requested historical data, even when it reports a newer head. Reads never advance settlement. No polling is needed. The service accepts structurally valid business errors, so check the actual allocation and its evidence before sealing.

Only `accrue` opens periods 2 and 3. The latest register remains the preceding period’s booked revision until you write the new period with `replace`. Use that head as the revision to replace. This creates a new entry and preserves the booked history. A rejected accrual leaves the existing ledger unchanged.

- `inspect_before_accrual` requires inspecting the actual current revision before booking.
- `current_period_unwritten` means that the ledger still belongs to a prior period.
- `unbalanced_register`, `bank_cap_exceeded` and `turnover_exceeded` leave the current period open. Recheck the accounts, allocation and credit balance and correct the full register before retrying.
- `accruals_pending` means that at least one interim close is still outstanding. Use `publish` for the third period.
