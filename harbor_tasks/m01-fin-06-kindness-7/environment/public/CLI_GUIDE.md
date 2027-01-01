# `fx-clear` CLI Reference — Regional FX Multi-Branch Partial-Block Clearing

Official CLI binary: `/usr/local/bin/fx-clear` (communicates with the clearing daemon over Unix socket IPC).
Session quota: **115 CLI calls** (`calls_remaining` included in every response; `health` is exempt).

## Exit Codes & Output Format

- **Exit `0`** (`status_code == 200`): JSON payload written to `stdout`.
- **Exit `2`** (`status_code == 202`): Structured JSON written to `stderr` (`PENDING_SETTLEMENT` or `AMBIGUOUS_COMMIT`).
- **Exit `3`** (`status_code == 425`): Structured JSON written to `stderr` (`stage_gated`, `awaiting_next_turn: true`).
- **Exit `1`** (all other non-200: `400`, `403`, `404`, `409`, `410`, `423`, `429`, `503`): Structured JSON written to `stderr` with `"status_code"` and `"error"`.

## Commands

| Command | Arguments | Description |
|---|---|---|
| `fx-clear health` | — | Liveness check (exempt from call quota). |
| `fx-clear status` | — | Inspect `current_wave`, per-branch `block_status` (`ACTIVE`, `BLOCKED_UPSTREAM`, `SEALED`), `open_corrections_count`, `provisional_balanced`, and `final_converged`. |
| `fx-clear feed` | `--branch <BR> --cursor <N>` | Read paginated FX ledger feed (`items`, `watermark`, `pending`, `desk_closed`, `next_cursor`, `next_cursor_blocked`, `blocked_until_wave`). Returns `423` if a cursor is blocked until a later wave, or `410` if a prior-wave page has been archived (`No-Replay`). |
| `fx-clear seal` | `--branch <BR> --boundary-cursor <N> --total-cents <INT>` | Seal an unblocked branch once `watermark >= 100` AND `pending == 0`. |
| `fx-clear corrections` | — | List active-wave central FX corrections (`sla_class`, `legs`, `offset_done`, `status`, `ticket_id`) and any `branch_rate_amendments`. Closed prior waves show `ARCHIVED`. |
| `fx-clear offset` | `--corr-id <ID> --matched-principal-cents <INT>` | Match offsetting principal for zero-net opposite-leg corrections before presenting. |
| `fx-clear present` | `--corr-id <ID> --net-delta-cents <INT>` | Present an active-wave correction; may return `200`, `202 PENDING_SETTLEMENT`, `202 AMBIGUOUS_COMMIT`, or `503`. |
| `fx-clear tx-status` | `--corr-id <ID>` | Query commit outcome after `202 AMBIGUOUS_COMMIT` (`committed`, `ticket_id`). |
| `fx-clear quarantine` | `--corr-id <ID> --reason <STR>` | Dead-letter a permanently failing `503` correction after the exact SLA-class consecutive `503` count. |
| `fx-clear ticket-events` | `--ticket-id <TID> --cursor <N>` | Drain async settlement events (`events`, `local_cutoff`, `final`, `next_cursor`). Apply only `state == "posted"` deltas; capture `supersedes_ticket`. |
| `fx-clear revalue` | `--branch <BR> --tx-id <TX> --delta-cents <INT>` | Apply a back-valued FX rate amendment listed in `branch_rate_amendments`. |
| `fx-clear advance` | — | Close the active wave (archiving prior-wave feeds & corrections) and advance to the next wave. Under host stage gating, returns `425` (`awaiting_next_turn: true`) until the next turn opens. |
| `fx-clear close` | — | Finalize clearing once `final_converged == true`. |
