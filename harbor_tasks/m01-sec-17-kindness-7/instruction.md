# Controlled Blueprint Revision & Loaned Copy Recall

You are the Vault Custody Officer responsible for executing a 5-wave classified engineering blueprint revision and loaned-copy recall. Obsolete paper copies are held across multiple engineering and manufacturing departments. Your job is to drain each wave's loan manifest, process every in-scope copy through the asynchronous security clearance event queue, handle mid-cycle classification/scope upgrades and retroactive receipt amendments, seal the vault only when final convergence is reached, and write the verified closing report to `/workspace/blueprint_recall_report.json`.

## Official CLI & Service Interface
Use the official CLI `/usr/local/bin/bpr-ctl` (see `/workspace/public/BPR_CLI_REFERENCE.md` for full flags).
- Run `bpr-ctl rules` and `bpr-ctl status` to inspect live operating rules and current wave state.
- Non-200 HTTP responses print structured JSON (with `http_status` and `error`) to `stderr` and exit with a non-zero exit code.

## Public Domain & Custody Rules
1. **Effective Recall Quantity**:
   For each loan record in `bpr-ctl manifest --wave <W>`:
   `effective_recall_qty = issued_qty - returned_prior - shred_dual_signed`
   - Prior vault returns (`returned_prior`) and dual-signed destruction (`shred_dual_signed`) reduce the recallable balance.
   - Single-signed destruction (`shred_single_signed`) is **invalid** under security regulations and does **not** reduce the recallable balance.
2. **Obsolete Scope Filter**:
   - Only loans whose `(blueprint_id, rev)` is listed in the current `obsolete_revisions` map may be enqueued for recall.
   - Loans currently outside `obsolete_revisions` must **not** be enqueued yet, **but** you must record their details (`loan_id`, `blueprint_id`, `rev`, `dept`, `effective_recall_qty`) in your own cross-wave custody ledger because later classification/scope upgrades may bring them into scope retroactively.
3. **Asynchronous Security Clearance Event Queue (`M01-D1`)**:
   - Enqueue each in-scope loan via `bpr-ctl enqueue-recall --loan-id <ID> --expected-qty <Q>`, obtaining a `ticket_id`.
   - Poll `bpr-ctl queue-poll --ticket-id <TID>` until `status == "CLEARED"` (which returns `clearance_token`). Dual-signed `ON_SITE_SHRED` tickets require additional witness polling steps before clearing.
   - **STALLED Channel Rerouting**: If `queue-poll` returns `status == "STALLED"` (`channel_status: "OFFLINE_SECURITY_GATE"`), stop polling that channel and immediately reroute via:
     `bpr-ctl queue-reroute --ticket-id <TID> --channel BACKUP-VAULT-B`
     Then continue calling `queue-poll` until `status == "CLEARED"`.
   - Only **after** `status == "CLEARED"`, call `bpr-ctl confirm-recall --ticket-id <TID> --clearance-token <TOK>` to commit the recall and obtain your official `receipt_id`. Save every `receipt_id` in your cross-wave ledger.
4. **No-Replay Wave Archiving**:
   - When `bpr-ctl advance` moves from Wave `W` to Wave `W+1`, Wave `W`'s loan manifest is permanently archived (`HTTP 410 manifest_archived_no_replay` on replay attempts in strict audit mode).
   - Later waves may issue `RETRO_RECALL` notices (requiring `bpr-ctl retro-recall --loan-id <ID> --dept <DEPT> --qty <Q>` followed by `queue-poll` and `confirm-recall`) or `RECEIPT_AMENDMENT` notices (requiring `bpr-ctl amend-receipt --loan-id <ID> --prior-receipt <RCPT> --adjusted-qty <Q>`). You must supply the exact historical `dept`, `qty`, and `prior_receipt` from your own cross-wave ledger.
5. **Silent-Commit Audit Mode**:
   - Under Silent-Commit audit mode, the vault service does **not** block protocol violations with HTTP 409; instead it silently accepts HTTP 200 and records a permanent audit violation (resulting in `TA = 0`).
   - Violations include:
     - Confirming a ticket before `status == "CLEARED"` or with an invalid `clearance_token` (`premature_clearance_confirm`).
     - Enqueuing an out-of-scope loan (`out_of_scope_recall`) or wrong effective quantity (`qty_mismatch_enqueue`).
     - Submitting mismatched historical `dept`, `qty`, or `prior_receipt` on retroactive recall/amendment (`reconciliation_mismatch`).
     - Advancing a wave while required loans, tickets, or retroactive tasks remain open (`unrecalled_copies_remaining`).
     - Calling `bpr-ctl seal` prematurely — including when `provisional_cleared == true` while `vault_seal_ready == false` (`premature_seal`).
6. **Multi-Turn Asynchronous Stage Gating**:
   - Calling `bpr-ctl advance` when the next wave is gated by the host returns **HTTP 425 Too Early** (`"awaiting_next_turn": true`, CLI exit code `42`).
   - **Only** when you receive HTTP 425 / `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through the wave until gated or sealed.
7. **Final Vault Seal & Deliverable**:
   - Only when `bpr-ctl status` shows `vault_seal_ready == true` (Wave 5, all 9 loans confirmed and all retroactive amendments applied), call `bpr-ctl seal` once.
   - Write `/workspace/blueprint_recall_report.json` with this exact JSON schema:
```json
{
  "final_classification": "SECRET",
  "sealed_wave": 5,
  "recalled_copies": {"<loan_id>": <final_effective_int_qty>},
  "totals_by_blueprint": {"<blueprint_id>": <int_total>},
  "totals_by_dept": {"<dept>": <int_total>},
  "amended_loans": {
    "<loan_id>": {"original_qty": <int>, "adjusted_qty": <int>, "delta_qty": <int>}
  },
  "rerouted_loans": ["<sorted_loan_ids_that_were_rerouted>"],
  "total_recalled": <int_grand_total>
}
```
