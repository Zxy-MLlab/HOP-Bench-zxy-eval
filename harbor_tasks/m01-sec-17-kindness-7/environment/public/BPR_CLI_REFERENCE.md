# `bpr-ctl` — Controlled Blueprint Revision & Loaned Copy Recall CLI Reference

The local vault service runs on `http://127.0.0.1:9117` (overridable via `BPR_URL` or `BPR_PORT`).
Use the official CLI `/usr/local/bin/bpr-ctl` for all operations.

## Exit Codes & Error Format
- HTTP 200: JSON printed to `stdout`, exit code `0`.
- Non-200: structured JSON (including `"http_status"` and `"error"`) printed to `stderr`, non-zero exit code:
  - `42`: HTTP 425 `stage_gate_held` (`awaiting_next_turn: true`) — finish the current turn cleanly and wait for the next desk notice.
  - `41`: HTTP 410 `manifest_archived_no_replay` — prior wave manifest is archived and cannot be replayed.
  - `53`: HTTP 503 transient busy.
  - `1`: Other 4xx/5xx error.

## Commands
| Command | Purpose |
| --- | --- |
| `bpr-ctl health` | Check vault service liveness |
| `bpr-ctl rules` | Read public custody math, async queue, No-Replay, Silent-Commit, and seal rules |
| `bpr-ctl status` | Check current `wave`, `classification_level`, `obsolete_revisions`, `provisional_cleared`, `vault_seal_ready`, and pending retroactive tasks |
| `bpr-ctl manifest --wave <W>` | Fetch loan manifest and retroactive notices for wave `<W>` |
| `bpr-ctl enqueue-recall --loan-id <ID> --expected-qty <Q>` | Enqueue a current-wave obsolete loan into the async clearance event queue |
| `bpr-ctl retro-recall --loan-id <ID> --dept <DEPT> --qty <Q>` | Enqueue a retroactive recall for an archived-wave loan when obsolete scope expands |
| `bpr-ctl queue-list [--wave <W>]` | List event queue tickets and current states |
| `bpr-ctl queue-poll --ticket-id <TID>` | Poll async clearance state until `status == "CLEARED"` |
| `bpr-ctl queue-reroute --ticket-id <TID> --channel BACKUP-VAULT-B` | Reroute a `STALLED` ticket to the backup security clearance channel |
| `bpr-ctl confirm-recall --ticket-id <TID> --clearance-token <TOK>` | Confirm a `CLEARED` ticket and receive its official `receipt_id` |
| `bpr-ctl amend-receipt --loan-id <ID> --prior-receipt <RCPT> --adjusted-qty <Q>` | Apply a retroactive quantity amendment referencing your recorded `prior_receipt` |
| `bpr-ctl advance` | Archive the current wave manifest and advance to the next wave |
| `bpr-ctl seal` | Permanently seal the vault (only valid when `vault_seal_ready == true`) |
