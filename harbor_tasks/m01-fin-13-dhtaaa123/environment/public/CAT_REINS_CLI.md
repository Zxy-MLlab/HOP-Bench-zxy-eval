# CAT-2026-ATL-13 — Catastrophe Reinsurance CLI Reference (`cat-reins`)

Transport: Unix Domain Socket JSON-RPC (`/run/cat_reins/dispatch.sock`).
Official CLI: `/usr/local/bin/cat-reins`.

## Exit Codes & Stderr Protocol
- `0` (`code: 200`): Request accepted or completed; JSON payload printed to `stdout`.
- `22` (`code: 202`): Actuarial gate not yet ready (`gate_pending`, `retryable: true`); JSON error printed to `stderr`. Keep polling.
- `42` (`code: 425`): Host stage gate held (`awaiting_next_turn: true`); JSON error printed to `stderr`. Finish the current turn cleanly and wait for the next desk notice.
- `53` (`code: 503`): Transient actuarial lock or downstream retrocession outage (`retryable: true`); JSON error printed to `stderr`.
- `29` (`code: 429`): Session call budget (`75` calls, excluding `health` and `425`) exceeded; JSON error printed to `stderr`.
- `1`: Other protocol/client error; JSON error printed to `stderr`.

## Commands
- `cat-reins health` — Check daemon socket readiness (does not consume call budget).
- `cat-reins status` — Inspect program state (`current_wave`, `target_ceded_usd`, `residual_gap_usd`, `xol_attachment_usd`, `l1_treaty_cap_usd`, `active_gate_id`, `active_gate_status`, `provisional_balanced`, `interim_audit_freeze`, `converged`, `closed`, `calls_used`, `call_budget`).
- `cat-reins treaties` — List all 8 reinsurance treaties (`treaty_id`, `reinsurer`, `layer_band`, `ceded_usd`, `max_limit_usd`, `effective_cap_usd`, `available_limit_usd`).
- `cat-reins gate-poll --gate <GATE_ID>` — Poll the active wave's asynchronous actuarial clearance gate until `status == "CLEARED"` and a `clearance_token` is issued.
  - `code 202` (`exit 22`): Gate is still under actuarial review; poll again.
  - `status == "STALLED_FEED"`: Primary actuarial feed stalled; invoke `cat-reins gate-reroute --gate <GATE_ID>`, then poll again until `CLEARED`.
- `cat-reins gate-reroute --gate <GATE_ID>` — Switch a `STALLED_FEED` actuarial gate to the backup feed.
- `cat-reins notices [--wave <N>]` — Fetch the current wave's clawback vouchers, retroactive recall orders, top-up directives, and retrocession confirmation tickets.
  - Under **No-Replay Archiving**, requesting an already-closed wave (`wave < current_wave`) returns `archived: true` with empty lists. Record all `voucher_id` and `clawback_usd` values in your own ledger before advancing!
- `cat-reins clawback --voucher <VID> --treaty <TID> --wave <W> --token <TOK>` — Apply a pending clawback voucher in the current wave.
- `cat-reins reverse --voucher <VID> --amount-usd <INT> --token <TOK>` — Reverse a recalled prior-wave voucher using the exact historical `clawback_usd` from your cross-wave ledger.
- `cat-reins topup --treaty <TID> --amount-usd <INT> --wave <W> --token <TOK>` — Dispatch a residual top-up per the current wave's directive (respecting `effective_cap_usd`).
- `cat-reins retro-confirm --ticket <TID>` — Attempt confirmation of an open retrocession ticket. If persistently returning `503` (`exit 53`), retry until `attempts == sla_retries` (exactly 3), then quarantine.
- `cat-reins retro-quarantine --ticket <TID> --token <TOK>` — Quarantine a persistently failing retrocession ticket after **exactly** `sla_retries` failed attempts.
- `cat-reins advance --token <TOK>` — Archive the current wave and advance to the next wave (or set `converged: true` after Wave 5). Retry on transient `503` (`transient_actuarial_lock`).
- `cat-reins check` — Verify `converged == true`, `residual_gap_usd == 0`, and `budget_ok == true`.
- `cat-reins close --token <TOK>` — Seal the converged settlement (using Wave 5's `clearance_token`) and return the authoritative closing JSON including `settlement_digest`.
