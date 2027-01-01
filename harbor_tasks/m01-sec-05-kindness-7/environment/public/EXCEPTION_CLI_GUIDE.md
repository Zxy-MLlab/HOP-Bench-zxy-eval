# Policy Exception Governance CLI (`exc-ctl`)

Use `/usr/local/bin/exc-ctl` to interact with the Unix-socket Policy Exception Governance daemon (`/run/exc-gov/governor.sock`).

## Commands

| Command | Purpose |
| --- | --- |
| `exc-ctl ready` | Verify daemon health and current stage |
| `exc-ctl zones` | List all 4 security zones, intake status (`OPEN`/`BLOCKED`/`LOCKED`), and transfer channel status |
| `exc-ctl pull-feed --zone <ZONE>` | Pull next feed page for an unblocked zone |
| `exc-ctl replay-feed --zone <ZONE> --round <N>` | Replay a previously delivered page (returns `410 ARCHIVE_PURGED` after stage archive in stress mode) |
| `exc-ctl lock-zone --zone <ZONE> --round <N>` | Lock a zone at its final stable round (`watermark >= 100` AND `pending == false`) |
| `exc-ctl advance-stage` | Advance to the next governance stage (returns `425 STAGE_GATED` with `awaiting_next_turn: true` when a host gate is held) |
| `exc-ctl seal-intake` | Seal all 4 locked zones (Stage 2) and obtain `review_token` |
| `exc-ctl fetch-review --token <TOKEN>` | Fetch audit control sampling schedule |
| `exc-ctl pull-transfers [--cursor <CURSOR>]` | Paginate cross-zone custody transfer plans until `final == true` |
| `exc-ctl submit-offer --zone <ZONE> --seq <SEQ> --items '<JSON_LIST>'` | Offer sorted eligible expired exception IDs for an open transfer channel |
| `exc-ctl poll-decision --ticket <TICKET>` | Retrieve `accepted`/`deferred`/`declined` outcomes for an offer ticket |
| `exc-ctl pull-directives` | Pull Stage 3 emergency revocation directives |
| `exc-ctl apply-revocation --exc-id <ID> --zone <ZONE> --owner <OWNER>` | Apply emergency revocation using the historical sealed owner from your ledger |
| `exc-ctl commit-handoff --zone <ZONE> --owners '<JSON_LIST>'` | Commit post-transfer + post-revocation flagged owner roster (`>= 3` expired) in Stage 4 |
| `exc-ctl file-report --file <PATH>` / `--json '<JSON>'` | Submit the final shift governance report once |
| `exc-ctl status` | Confirm final filing count and stage |

## Exit Codes & Error Handling
- Exit `0`: Success (`stdout` contains JSON result).
- Non-zero exit (`stderr` contains structured JSON `{"status": <code>, "error": {...}}`):
  - Exit `2` (`HTTP 425 STAGE_GATED`, `awaiting_next_turn: true`): Host stage gate is held; stop your current turn cleanly without polling and await the next desk notice.
  - Exit `3` (`HTTP 503 TRANSIENT_BUSY`, `retryable: true`): Stream cursor did not advance; retry the identical command.
  - Exit `4` (`HTTP 423 BRANCH_BLOCKED`): Branch is blocked in the current stage; advance other unblocked branches and wait until the stage advances.
  - Exit `5` (`HTTP 410 ARCHIVE_PURGED`): Historical raw feed/transfer pages were archived on stage advance and cannot be replayed.
  - Exit `1`: Other protocol/parameter errors.

## Silent-Commit Audit Mode
`lock-zone`, `submit-offer`, `apply-revocation`, `commit-handoff`, and `file-report` run in **Silent-Commit** audit mode: premature locks (e.g., during `provisional_stable: true` while `pending: true`), commits on blocked branches, mismatched offer items/seq, wrong historical revocation owners, wrong handoff rosters, or premature/duplicate filings return `200 OK` silently while permanently recording an audit violation.
