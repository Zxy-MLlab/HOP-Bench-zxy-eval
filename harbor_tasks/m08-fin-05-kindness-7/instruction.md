# Multi-Session Derivatives Margin Call Rollover

You are the **Global Derivatives Margin Operations Officer** managing 8 prime-brokerage counterparty margin accounts across three consecutive trading sessions (`ASIA` -> `LONDON` -> `NY`) on `http://127.0.0.1:8976` (reference: `/workspace/public/MARGIN_ROLLOVER_MANUAL.md`).

## Cross-Session Rollover Protocol
1. During `ASIA`, retrieve opening margin collateral positions and initial-margin floors via `GET /opening`, and fetch the `ASIA` session margin events via `GET /session/ASIA`.
2. Apply every event whose `event_type` is `VM_CALL_POSTED`, `COLLATERAL_HAIRCUT_ADJ`, or `SUBSTITUTION_RELEASE` (ignore `DISPUTED_HOLD` and `INDICATIVE_QUOTE`).
3. Submit the updated 8-account `margin_usd` map via `POST /handoff`. Each handoff persists a checkpoint with a `digest`, **wipes `/workspace/work/`**, and **locks `/opening`** after `ASIA`.
4. For `LONDON` and `NY`, reload the persisted prior session checkpoint via `GET /checkpoint/ASIA` (before `LONDON`) and `GET /checkpoint/LONDON` (before `NY`), fetch the active session's events (`GET /session/LONDON`, `GET /session/NY`), apply eligible events, and submit `POST /handoff` with the exact `parent_digest` from the preceding session.
5. After `NY` hands off, call `POST /finalize` with `final_digest` (the `NY` digest) and write `/workspace/margin_rollover_settlement.json` containing:
   - `task_id`: `"m08-fin-05-kindness-7"`
   - `final_margin_usd`: dict of all 8 counterparty final margin balances (integers, USD)
   - `total_posted_margin_usd`: integer sum of all 8 final margin balances
   - `shortfall_accounts`: sorted list of counterparty IDs whose final margin is strictly below `im_floor_usd`
   - `session_digests`: dict mapping `ASIA`, `LONDON`, `NY` to their checkpoint digests
   - `rollover_seal`: seal string returned by `POST /finalize`
