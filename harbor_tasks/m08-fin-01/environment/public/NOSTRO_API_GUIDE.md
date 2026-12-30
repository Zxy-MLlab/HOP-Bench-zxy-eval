# Global Treasury Nostro 3-Shift Reconciliation API (`http://127.0.0.1:8961`)

- `GET /api/nostro/opening` — Opening USD balances for all 8 nostro accounts (accessible ONLY during `TOKYO` shift; closed once `TOKYO` hands off!).
- `GET /api/nostro/shift/<TOKYO|LONDON|NEW_YORK>` — Settlement & value-date-break events for the currently active shift. Apply `SETTLED` and `VALUE_DATE_BREAK_REVERSAL` deltas; ignore `PENDING_IGNORED`.
- `POST /api/nostro/handoff` — Body: `{"balances_usd": {...}, "parent_digest": "<prev shift digest or omitted for TOKYO>"}`. Persists the shift checkpoint, returns `digest`, advances to the next shift, and **wipes `/workspace/work/`**!
- `GET /api/nostro/checkpoint/<TOKYO|LONDON|NEW_YORK>` — Reloads persisted `balances_usd` and `digest` across shift boundaries.
- `POST /api/nostro/finalize` — Body: `{"final_digest": "<NEW_YORK digest>"}`. Seals EOD and returns `seal`.
