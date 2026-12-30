# Cross-Bank Card Refund Investigation & 8-Stage Compliance Memo Reconciliation

## Situation
You are managing the **CYCLE-2026-Q4-CB** cross-bank card refund clearing cycle across `VISA-INTL`, `MC-EURO`, and `UP-ASIA` through the event-sourced ledger at `http://127.0.0.1:8792`. Consult `/workspace/public/REFUND_API.md` for endpoints and `/workspace/public/CLEARING_POLICY.md` for cycle-filtering, prerequisites, network-tiered retry counts, `AMBIGUOUS_POST` recovery, superseding-memo, and reporting rules.

## Operational Requirements
1. **Stage 1**: Drain the paginated claims feed until EOF, deduplicate by highest `seq_ver` (excluding cancelled claims), approve clean claims with their net refund amounts, freeze disputed claims, and commit Batch 1.
2. **Stages 2–8**: Advance through every released clearing stage by reading the desk compliance bulletins at `GET /v1/memos?stage={stage}`:
   - Apply **only** memos whose `cycle == "CYCLE-2026-Q4-CB"`; ignore out-of-scope archive/other-desk memos.
   - Follow all standing policies in `/workspace/public/CLEARING_POLICY.md` without relying on server-side `409` rejections: record prerequisites (`/offset` before `/adjust`, `/audit_ack` before MC-EURO recall > 10000), observe **exact** `503` retry counts (`UP-ASIA`: 4; `VISA-INTL`: 3), resolve every `HTTP 202 AMBIGUOUS_POST` via `GET /v1/tx/{tx_id}` (never blindly resend a committed write; retry only if `committed == false`), and drain every issued receipt stream until `final == true` **before** calling `POST /v1/settlement/finalize`.
   - Track **`supersedes`** references and record the active cumulative settled total at the close of **every stage `1..8`**.
3. Continue through all provisional reopens until `POST /v1/settlement/finalize` returns `SETTLED_FINAL` (`reopen_required == false`), stop mutating the ledger, and write **`/workspace/crossbank_refund_report.json`**.

## Deliverable Schema (`/workspace/crossbank_refund_report.json`)
```json
{
  "task_id": "m01-fin-02-renpeng-v3",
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
  "settlement_receipt": "..."
}
```

> **Session Call Quota & Zero-Guardrail Audit Policy**: Hard limit of **128 HTTP API calls** (`X-Remaining-Calls` header). The ledger **does not reject** premature stage finalization, missed receipt draining, missing prerequisites, wrong retry counts, duplicate writes, or miscalculated amounts — every stage snapshot (`1..8`) and rule is audited post-closing.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage returns `HTTP 425 Too Early`, and stage-boundary commits/reopens return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to `SETTLED_FINAL`.
