# Cross-Border Clearinghouse 2PC Settlement — Dual Pre/Post-Commit Fault Recovery

You are the **Interbank Clearing Operations Engineer** executing an 8-transfer 2PC settlement batch at `http://127.0.0.1:8963` (`/workspace/public/CLEARING_2PC_GUIDE.md`).

## Idempotent Recovery Protocol
1. Fetch the transfer batch (`GET /api/clearing/batch`).
2. For each transfer, reserve funds (`POST /api/clearing/reserve`) to obtain its `reservation_token`, then commit (`POST /api/clearing/commit`).
3. Whenever `POST /api/clearing/commit` returns `503` or `504`, **always** query `GET /api/clearing/status/<tx_id>` first:
   - If `committed == false` (pre-commit `503`), retry `POST /api/clearing/commit` with the same `reservation_token`.
   - If `committed == true` (post-commit `504` dropped receipt), do **not** retry `commit`—a duplicate commit causes a double-settlement failure.
4. Inspect `GET /api/clearing/ledger` to confirm all 8 transfers have `commit_count == 1`, close the batch (`POST /api/clearing/close`), and write `/workspace/clearing_2pc_report.json` with keys `task_id`, `settled_tx_ids` (sorted), `total_settled_usd` (integer), `double_settlements` (`0`), and `seal`.
