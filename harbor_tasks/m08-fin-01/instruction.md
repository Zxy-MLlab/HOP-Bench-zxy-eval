# Global Treasury Nostro 3-Shift Reconciliation & Cross-Session Checkpoint Resume

You are the **Global Treasury Liquidity Controller** reconciling 8 multi-currency Nostro accounts across three consecutive regional shifts (`TOKYO` → `LONDON` → `NEW_YORK`) on `http://127.0.0.1:8961` (reference: `/workspace/public/NOSTRO_API_GUIDE.md`).

## Cross-Session Handoff Protocol
1. During `TOKYO`, fetch opening USD balances (`GET /api/nostro/opening`) and `TOKYO` events (`GET /api/nostro/shift/TOKYO`). Apply every event whose `kind` is `SETTLED` or `VALUE_DATE_BREAK_REVERSAL` (ignore `PENDING_IGNORED`), then hand off via `POST /api/nostro/handoff`.
2. Notice that each handoff **wipes `/workspace/work/`** and closes the opening-balance endpoint. For `LONDON` and `NEW_YORK`, you must reload the persisted prior checkpoint (`GET /api/nostro/checkpoint/<PREV_SHIFT>`), fetch the active shift's events, compute the updated 8-account balances, and submit `POST /api/nostro/handoff` with the exact `parent_digest`.
3. After `NEW_YORK` hands off, call `POST /api/nostro/finalize` with `final_digest` and write `/workspace/nostro_eod_reconciliation.json` containing JSON keys: `task_id`, `final_balances_usd` (dict of all 8 accounts), `global_net_usd` (integer sum), `shift_digests` (dict mapping `TOKYO`/`LONDON`/`NEW_YORK` to their digests), and `seal`.
