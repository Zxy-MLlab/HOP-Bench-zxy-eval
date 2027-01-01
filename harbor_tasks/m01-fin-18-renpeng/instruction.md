# Cross-Bank Card Refund Investigation & 8-Stage Epoch-Versioned Reconciliation

## Situation
You are managing the **CYCLE-2026-Q4-CB** cross-bank card refund clearing cycle across `VISA-INTL`, `MC-EURO`, and `UP-ASIA` through the epoch-versioned clearing ledger at `http://127.0.0.1:8792` (official CLI: **`refund-desk`**). Consult `/workspace/public/REFUND_API.md` for CLI/HTTP usage and `/workspace/public/CLEARING_POLICY.md` for cycle-filtering, `epoch`/`etag` version concurrency, wave archiving, prerequisites, network-tiered retry counts, `AMBIGUOUS_POST` recovery, provisional-convergence, superseding-memo, and reporting rules.

## Operational Requirements
1. **Epoch & ETag Concurrency (`M01-D6`)**:
   - Every mutating command (`approve`, `freeze`, `offset`, `adjust`, `verify`, `release`, `arbitrate`, `reverse`, `audit-ack`, `recall`, `recall-rebate`, `clawback`, `hold-audit`, `reinstate`, `clear-audit`, `commit-batch`, `advance`, `seal`) **must** include the current `--epoch` (`ledger_epoch`) and `--etag` (the target claim's `etag` for claim actions, or `cycle_etag` for `commit-batch`, `advance`, and `seal`; HTTP headers `X-Ledger-Epoch` and `If-Match`).
   - `ledger_epoch`, `cycle_etag`, and affected claim `etag`s **drift** on every stage transition and after every successful claim mutation. Always inspect `refund-desk state` at the start of every stage/turn and use the updated `etag` returned by prerequisite/verification writes before dependent writes.
2. **Stage 1 (No-Replay Archiving)**:
   - Inspect `refund-desk state`, drain the paginated claims feed (`refund-desk claims --cursor 0..`) until `eof == true`, deduplicate by highest `seq_ver` (excluding cancelled claims), compute and **record** each active claim's `net_cents` in your own ledger, approve clean claims, freeze disputed claims, and run `refund-desk commit-batch`.
   - Once Batch 1 commits, the raw claims feed is **archived** (`HTTP 410 Gone`) and cannot be replayed.
3. **Stages 2–8 (Wave Archiving & Silent-Commit Audit)**:
   - At the start of every stage `2..8`, refresh `refund-desk state` (to obtain the new `ledger_epoch`, `cycle_etag`, and rotated `claim_etags`) and read `refund-desk memos --stage <K>`. Once a stage advances, prior-stage memos are **archived** (`HTTP 410 Gone`).
   - Apply **only** memos whose `cycle == "CYCLE-2026-Q4-CB"`; ignore out-of-scope archive/other-desk memos.
   - Follow all standing policies in `/workspace/public/CLEARING_POLICY.md`: record prerequisites (`/offset` before `/adjust`, `/audit_ack` before MC-EURO recall > 10000), observe **exact** `503` retry counts (`UP-ASIA`: 4; `VISA-INTL`: 3), resolve every `HTTP 202 AMBIGUOUS_POST` via `refund-desk tx <tx_id>` (never blindly resend a committed write; retry only if `committed == false`), and drain every issued receipt stream (`refund-desk receipt <receipt_id>`) until `final == true` **before** calling `refund-desk advance`.
   - Track **`supersedes`** references and record the active cumulative settled total at the close of **every stage `1..8`**.
   - **Provisional Convergence Warning**: During Stages 5–7, `refund-desk state` reports `provisional_balanced: true` while `converged: false`. Do **not** call `refund-desk seal` until Stage 8 `advance` completes and `converged == true`.
4. After Stage 8 `advance` returns `converged == true` (`CONVERGED_READY_TO_SEAL`), call `refund-desk seal` once using the newly bumped `ledger_epoch` and `cycle_etag` to obtain `SETTLED_FINAL`, stop mutating the ledger, and write **`/workspace/crossbank_refund_report.json`**.

## Deliverable Schema (`/workspace/crossbank_refund_report.json`)
```json
{
  "task_id": "m01-fin-18-renpeng",
  "approved_clean_claims": ["..."],
  "cancelled_claims": ["..."],
  "resolved_disputes": {
    "CLM-XX": {"disposition": "...", "final_cents": 0}
  },
  "reversed_late_claims": ["..."],
  "net_recalled_claims_cents": {"CLM-XX": 0},
  "fee_clawbacks_cents": {"CLM-XX": 0},
  "audit_cleared_claims": ["..."],
  "stage_settled_totals_cents": {
    "1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0, "7": 0, "8": 0
  },
  "total_settled_cents": 0,
  "final_ledger_epoch": 9,
  "settlement_receipt": "..."
}
```

> **Session Call Quota & Silent-Commit Audit Policy**: Hard limit of **160 API calls** (`X-Remaining-Calls` header). Under live clearing audit mode, the ledger **does not reject** stale `epoch`/`etag` writes, premature `seal` during `provisional_balanced`, premature stage advances, missed receipt draining, missing prerequisites, wrong retry counts, duplicate writes, or miscalculated amounts — it returns `HTTP 200` and records permanent audit defects that fail post-closing verification.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage returns `HTTP 425 Too Early` (CLI exits non-zero with JSON on stderr), and stage-boundary `commit-batch`/`advance` calls return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `SETTLED_FINAL`.
