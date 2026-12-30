# Cross-Shift Clearinghouse Liquidity Sweep

You are the **Clearinghouse Intraday Liquidity Operator** managing 8 direct-clearing settlement banks across three consecutive clearing windows (`MORNING` -> `MIDDAY` -> `EOD`) using the `liq-sweep` CLI (`/usr/local/bin/liq-sweep`; reference: `/workspace/public/LIQ_SWEEP_CLI_MANUAL.md`).

## Cross-Shift Sweep Protocol
1. During `MORNING`, run `liq-sweep opening` to load opening liquidity pools and target buffers, and `liq-sweep window --window MORNING` to fetch the `MORNING` sweep instructions.
2. Apply every instruction whose `instruction_type` is `RTGS_INFLOW`, `SWEEP_OUTFLOW`, or `REPO_TOPUP` (ignore `QUEUED_UNSETTLED` and `RECALLED_INSTRUCTION`).
3. Hand off `MORNING` via `liq-sweep handoff --balances-json '<json>'`. Each handoff persists a checkpoint with a `digest`, **wipes `/workspace/work/`**, and **locks `/opening`** after `MORNING`.
4. For `MIDDAY` and `EOD`, reload the persisted prior checkpoint (`liq-sweep checkpoint --window MORNING` before `MIDDAY`, and `liq-sweep checkpoint --window MIDDAY` before `EOD`), fetch the active window's instructions (`liq-sweep window --window MIDDAY`, `liq-sweep window --window EOD`), apply eligible instructions, and submit `liq-sweep handoff --balances-json '<json>' --parent-digest <PREV_DIGEST>`.
5. After `EOD` hands off, run `liq-sweep close --final-digest <EOD_DIGEST>` to seal the clearing cycle and write `/workspace/clearing_liquidity_sweep.json` containing:
   - `task_id`: `"m08-fin-07-fyzev"`
   - `final_liquidity_usd`: dict of all 8 settlement bank final liquidity balances (integers, USD)
   - `total_clearing_liquidity_usd`: integer sum of all 8 final liquidity balances
   - `buffer_breach_banks`: sorted list of settlement bank IDs whose final liquidity is strictly below `target_buffer_usd`
   - `window_digests`: dict mapping `MORNING`, `MIDDAY`, `EOD` to their checkpoint digests
   - `clearing_seal`: seal string returned by `liq-sweep close`
