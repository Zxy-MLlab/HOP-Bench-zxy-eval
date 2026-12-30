# Derivatives Margin Call Rollover API Manual

Base URL: `http://127.0.0.1:8976`

## Sessions
Trading sessions execute strictly in order: `ASIA` -> `LONDON` -> `NY`.

## Endpoints
- `GET /health`
  - Service liveness probe.
- `GET /opening`
  - Available only during `ASIA`. Returns `opening_margin_usd` and `im_floor_usd` for all 8 counterparty accounts.
  - **Locked (HTTP 403)** permanently after `ASIA` hands off.
- `GET /session/{ASIA|LONDON|NY}`
  - Returns the margin events for the currently active session.
  - Apply `delta_usd` when `event_type` is one of `VM_CALL_POSTED`, `COLLATERAL_HAIRCUT_ADJ`, `SUBSTITUTION_RELEASE`.
  - Ignore `DISPUTED_HOLD` and `INDICATIVE_QUOTE`.
- `GET /checkpoint/{ASIA|LONDON|NY}`
  - Reloads the persisted checkpoint (`margin_usd`, `im_floor_usd`, `digest`) for a completed session.
- `POST /handoff`
  - JSON body: `{"margin_usd": {<8 accounts>}, "parent_digest": "<prev_digest>"}` (`parent_digest` omitted for `ASIA`, required for `LONDON` and `NY`).
  - Persists the session checkpoint, advances to the next session, and **wipes `/workspace/work/`**.
  - Returns `{"handed_off": "<SESSION>", "digest": "<hex>", "next_session": "...", "workspace_work_wiped": true}`.
- `POST /finalize`
  - Available only after `NY` hands off.
  - JSON body: `{"final_digest": "<NY_digest>"}`.
  - Seals the daily margin rollover and returns `{"status": "SEALED", "rollover_seal": "...", "final_digest": "..."}`.

## Deliverable
Write `/workspace/margin_rollover_settlement.json` with keys:
- `task_id`
- `final_margin_usd`
- `total_posted_margin_usd`
- `shortfall_accounts`
- `session_digests`
- `rollover_seal`
