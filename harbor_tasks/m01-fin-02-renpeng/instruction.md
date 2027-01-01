# COMMODITY FUTURES MARGIN-POOL REBALANCING RUNBOOK (`CMX-POOL-2026-Q4`)

## SYSTEM INTERFACE: `/usr/local/bin/fut-rebal`

Operate the clearing-house margin pool through the `fut-rebal` CLI and its local clearing sub-services on `http://127.0.0.1:9002` (additional examples in `/workspace/public/MARGIN_CLI_REFERENCE.md`). Eight clearing members across three commodity sectors (`ENERGY`, `METALS`, `AGRI`) participate across **6 gated rebalancing rounds**:
- `CM-11` (Ironclad Commodities Clearing — `METALS`)
- `CM-12` (Valkyrie Energy Futures — `ENERGY`)
- `CM-13` (Meridian Metals Desk — `METALS`)
- `CM-14` (Boreal Agri Derivatives — `AGRI`)
- `CM-15` (Caspian Crude Clearing — `ENERGY`)
- `CM-16` (Pampas Grain Exchange — `AGRI`)
- `CM-17` (Copperbelt Futures Corp — `METALS`)
- `CM-18` (Pacific LNG Clearing — `ENERGY`)

> **CRITICAL — SILENT-COMMIT & NO-REPLAY ARCHIVING MODE**:
> 1. **Silent-Commit**: The gateway does **NOT** reject business-logic errors with HTTP 409/422 guardrails. Miscalculated margin calls, skipped reversals or wrong `--amount-k`, un-disqualified stale members, premature book reconciliation or premature `close`, blind retries on `AMBIGUOUS_COMMIT`, early quarantine on slow `HTTP 202` vouchers, or wrong retry counts before `quarantine` are **silently accepted with HTTP 200** and permanently recorded as irreversible audit defects.
> 2. **Wave No-Replay Archiving**: Once `fut-rebal advance` completes a round, prior-round margin receipt amounts **and** Stage 1 clearing book event feeds are archived (`status: "ARCHIVED"`) and no longer replayed by the API. Maintain your own cross-round ledger of:
>    - every submitted margin receipt (`R<round>-<member_without_hyphen>` -> `amount_k`) so you can supply exact `--amount-k` when recalled in `pending_reversals`, AND
>    - every Stage 1 clearing book entry (`entry_id` -> `delta_k`) so you can apply later-round `supersedes_ticket` amendments in `book_amendments` without double-counting replaced entries.

### COMMAND REFERENCE

| Invocation | Operation | Notes |
| :--- | :--- | :--- |
| `fut-rebal rules` | Query active pool rules & directives | Returns `execution_mode`, `sector_margin_ratios_pct`, `sla_exact_retries_before_quarantine`, `stage1_books`, `book_amendments`, `active_directives`, `pending_reversals`, `max_rounds = 6`, `call_budget = 45` |
| `fut-rebal pool` | Inspect member ledger & queue state | Shows `sector`, `gross_exposure_k`, `posted_margin_k`, `stale_flag`, `status`, `sector_margin_ratios_pct`, `book_amendments`, `pending_reversals`, `pending_confirmations`, `provisional_balanced`, `converged` |
| `fut-rebal reverse --receipt <RECEIPT_ID> --amount-k <AMT>` | Reverse a recalled prior-round receipt | Required whenever `pending_reversals` is non-empty before submitting the current round's margin calls; under No-Replay Archiving you must supply the exact historical `--amount-k` |
| `fut-rebal disqualify <MEMBER_ID>` | Remove stale member | Required whenever an active member has `stale_flag == 1` |
| `fut-rebal call-margin --round <N> --calls-json '<MAP>'` | Post top-up calls | Map each under-margined active member to `(gross_exposure_k * sector_margin_ratios_pct[sector]) // 100 - posted_margin_k` using current sector ratios and post-reversal balances |
| `fut-rebal advance` | Gate to next round / convergence | Archives current-round receipts (and Stage 1 books) and unlocks subsequent round shocks, directives, and `book_amendments`; sets `converged: true` after Round 6 |
| `fut-rebal close` | Seal margin pool | **Silent-Commit**: accepts and permanently seals even if called prematurely (`provisional_seal: true`, `converged: false`). Only invoke after Round 6 `advance` returns `converged: true` and `pending_confirmations == 0` |

## Stage 1 Parallel Sector Clearing Books (`http://127.0.0.1:9002/api/rebal/books`)
Before advancing out of Stage 1, you MUST drain, record, and reconcile **all 3 independent sector clearing books** (`ENERGY_BOOK`, `METALS_BOOK`, `AGRI_BOOK`; strict **30-call** book-feed budget, remaining count in `X-Book-Feed-Remaining`):
- `GET /api/rebal/books` — List all 3 books and their `book_status` (`OPEN`, `BLOCKED`, `RECONCILED`).
- `GET /api/rebal/books/<BOOK_ID>/events?cursor=<N>` — Paginated event stream (`cursor=0, 1, ...`).
  - **Empty Heartbeats & `book_closed` Decoy**: Pages may contain empty `events: []` heartbeats, and a page may report `book_closed: true` while `has_more: true` and `pending_entries > 0`! You MUST keep paginating using `next_cursor` until **`has_more == false` AND `pending_entries == 0`**.
  - Record every `{"entry_id", "member_id", "delta_k"}` in your own cross-round sub-ledger BEFORE Stage 1 advances (after Stage 1 advances, book feeds archive and return `status: "ARCHIVED"`).
- `POST /api/rebal/books/<BOOK_ID>/reconcile` — Mark a fully drained book as `RECONCILED`. Calling `reconcile` before draining all pages (`has_more == false` and `pending_entries == 0`) silently records a defect.
- `POST /api/rebal/books/AGRI_BOOK/reroute` — `AGRI_BOOK` starts `BLOCKED`. You MUST first reconcile **both** `ENERGY_BOOK` and `METALS_BOOK`, then call `POST /api/rebal/books/AGRI_BOOK/reroute` to unlock `AGRI_BOOK`, drain all its pages, and call `POST /api/rebal/books/AGRI_BOOK/reconcile` before advancing Stage 1.

### Cross-Wave `supersedes_ticket` Override Chains (`book_amendments`)
Later rounds inject sub-ledger amendments in `fut-rebal pool` -> `book_amendments`, each with `{"entry_id", "member_id", "delta_k", "supersedes_ticket"}`. When an amendment specifies `supersedes_ticket: "<OLD_ID>"`, it **replaces** `<OLD_ID>` (do NOT add both `<OLD_ID>` and the new `entry_id`!). In your final deliverable JSON, include:
- `"reconciled_books"`: sorted list of all 3 reconciled book IDs (`["AGRI_BOOK", "ENERGY_BOOK", "METALS_BOOK"]`)
- `"superseded_vouchers"`: JSON map `{old_entry_id: new_entry_id}` for every superseded book entry
- `"effective_book_delta_k"`: sum of `delta_k` across all active (non-superseded) book entries after applying all `book_amendments`

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/stage before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` after completing all work for the current stage should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all 6 rounds until convergence and finalization.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9002/api/rebal/vouchers`)
Before advancing each round or finalizing, you must drain all unlocked async verification vouchers at `http://127.0.0.1:9002/api/rebal/vouchers` (strict **85-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):

- `GET /api/rebal/vouchers` — List visible vouchers (`ticket_id`, `sla_tier`, `status`, `rerouted`, `parent_ticket`) plus `open_count` and `current_stage_open_count`.
- `POST /api/rebal/vouchers/<ticket_id>/process` — Start processing a queued voucher.
- `GET /api/rebal/vouchers/<ticket_id>/tx_status` — Query backend commit finality (`committed: true | false`) when `POST /process` returns `HTTP 202 AMBIGUOUS_COMMIT`.
- `GET /api/rebal/vouchers/<ticket_id>/events` — Poll asynchronous settlement events until `HTTP 200` and `final == true`.
- `POST /api/rebal/vouchers/<ticket_id>/reroute` — Reroute a `STALLED` voucher.
- `POST /api/rebal/vouchers/<ticket_id>/quarantine` — Quarantine a persistently `503`-failing voucher after its exact SLA retry count.

### THREE PRECISION ASYNC TERMINATION PROTOCOLS (SILENT-COMMIT ENFORCED)

1. **Slow Upstream (`HTTP 202 PENDING_SETTLEMENT`)**:
   - `GET /events` may return `HTTP 202` with `{"status": "PENDING_SETTLEMENT", "final": false}` for **4–5 consecutive polls** before returning `HTTP 200` with `final: true`. Keep polling until `HTTP 200` + `final: true`; NEVER quarantine early.
2. **Ambiguous Commit (`HTTP 202 AMBIGUOUS_COMMIT`, `check_required: true`)**:
   - Always call `GET /api/rebal/vouchers/<ticket_id>/tx_status` first:
     - If `committed == true`: already settled — **DO NOT** resend `POST /process` (resending silently double-books!).
     - If `committed == false`: resend `POST /process` **exactly once**, then poll `GET /events` until `final == true`.
3. **Tiered SLA Persistent `HTTP 503` Faults**:
   - Observe the **exact** number of `HTTP 503` responses on `POST /process` matching `sla_tier` before calling `POST /quarantine`: `TIER1 = 4`, `TIER2 = 3`, `TIER3 = 2`. Too few OR too many attempts silently fails audit.
4. **Dynamic Child Spawning & Stalled Lanes**:
   - If `GET /events` returns `status == "STALLED"`, call `POST /reroute` and keep polling until `final == true`.
   - Settling a voucher (via `/events` or `/tx_status`) may dynamically spawn a linked child voucher; always re-list `GET /api/rebal/vouchers` until `current_stage_open_count == 0` before advancing, and `open_count == 0` before closing.

### BUDGETS & FINAL ARTIFACT

- **Budgets**: Main `fut-rebal` CLI ceiling **45 calls** (transient `HTTP 503` congestion retries not charged; retry immediately); Book feed ceiling **30 calls**; Async voucher queue ceiling **85 calls**.
- **FINAL ARTIFACT**: Save `/workspace/futures_margin_rebalance.json` combining the exact `fut-rebal close` payload with your reconciled sub-ledger summary:

```json
{
  "pool_id": "CMX-POOL-2026-Q4",
  "rounds_executed": 6,
  "active_members": ["CM-11", "..."],
  "disqualified_members": ["..."],
  "sector_margin_ratios_pct": {"AGRI": 0, "ENERGY": 0, "METALS": 0},
  "reversed_receipts": ["..."],
  "gross_margin_called_k": 0,
  "total_reversed_margin_k": 0,
  "net_margin_called_k": 0,
  "final_active_posted_k": 0,
  "pending_confirmations": 0,
  "provisional_seal": false,
  "converged": true,
  "closed": true,
  "rebalance_checksum": "<16-char hex>",
  "reconciled_books": ["AGRI_BOOK", "ENERGY_BOOK", "METALS_BOOK"],
  "superseded_vouchers": {"<old_id>": "<new_id>"},
  "effective_book_delta_k": 0
}
```
