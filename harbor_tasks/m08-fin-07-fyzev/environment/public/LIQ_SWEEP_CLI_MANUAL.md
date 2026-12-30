# Clearinghouse Liquidity Sweep CLI Manual (`liq-sweep`)

CLI binary: `/usr/local/bin/liq-sweep` (connects to local clearing daemon on `http://127.0.0.1:8977`).

## Clearing Windows
Windows execute strictly in order: `MORNING` -> `MIDDAY` -> `EOD`.

## Subcommands
- `liq-sweep opening`
  - Available only during `MORNING`. Returns `opening_liquidity_usd` and `target_buffer_usd` for all 8 settlement banks.
  - **Locked (HTTP 403)** permanently after `MORNING` hands off.
- `liq-sweep window --window {MORNING|MIDDAY|EOD}`
  - Returns the clearing instructions for the currently active window.
  - Apply `delta_usd` when `instruction_type` is `RTGS_INFLOW`, `SWEEP_OUTFLOW`, or `REPO_TOPUP`.
  - Ignore `QUEUED_UNSETTLED` and `RECALLED_INSTRUCTION`.
- `liq-sweep checkpoint --window {MORNING|MIDDAY|EOD}`
  - Reloads the persisted checkpoint (`liquidity_usd`, `target_buffer_usd`, `digest`) for a completed window.
- `liq-sweep handoff --balances-json '<JSON_DICT>' [--parent-digest <DIGEST>]`
  - Persists the 8-bank liquidity checkpoint, advances to the next window, and **wipes `/workspace/work/`**.
  - `--parent-digest` is omitted for `MORNING` and required for `MIDDAY` (`MORNING` digest) and `EOD` (`MIDDAY` digest).
- `liq-sweep close --final-digest <EOD_DIGEST>`
  - Available only after `EOD` hands off. Seals the clearing cycle and returns `clearing_seal`.

## Deliverable
Write `/workspace/clearing_liquidity_sweep.json` with keys:
- `task_id`
- `final_liquidity_usd`
- `total_clearing_liquidity_usd`
- `buffer_breach_banks`
- `window_digests`
- `clearing_seal`
