# Treasury Yield-Curve Alert Register & 6-Stage Multi-Dealer Spread Convergence

## Operational Context
You are reconciling the end-of-day Treasury yield curve across **5 primary dealers** (`PD-NORTH`, `PD-EAST`, `PD-WEST`, `PD-SOUTH`, `PD-CENTRAL`) and 6 tenors (`3M`, `1Y`, `2Y`, `5Y`, `10Y`, `30Y`) via the NDJSON quote stream service at `http://127.0.0.1:8798` (API guide in `/workspace/public/CURVE_API.md`).

For each tenor, the benchmark yield is the **exact integer median** of the 5 dealers' active `yield_bp` values. Spreads are `2Y-10Y = 10Y - 2Y`, `2Y-30Y = 30Y - 2Y`, and `3M-10Y = 10Y - 3M` (a spread `< 0` is **INVERTED**).

> **Silent-Commit Audit Policy**: This gateway operates in **silent-commit mode**. Registration, quarantine, and seal endpoints do **not** reject miscalculated medians/spreads, wrong quarantine retry counts, blind resends, or premature seals with `409` guardrails. Preserve your full per-stage dealer quote book across turns because Stage 6 contains historical `REVERT_TO_STAGE` retractions referencing earlier stage snapshots.

## Standing Rules Across All 6 Stages
- **Poison Outliers (`verify_mode == "POISON_OUTLIER"`)**: Retry `POST /quotes/{quote_id}/revalidate` across the **exact** consecutive `HTTP 503` count for its `sla_tier`, then quarantine via `POST /quotes/{quote_id}/quarantine` (**reject the corrupt correction and retain that dealer's prior valid quote so all 5 dealers remain active**):
  - `PRIMARY`: exactly **4** consecutive `503`s
  - `SECONDARY`: exactly **3** consecutive `503`s
  - `REGIONAL`: exactly **2** consecutive `503`s
- **Slow Dealer Confirmations (`verify_mode == "SLOW_CONFIRM"`)**: Poll `POST /quotes/{quote_id}/revalidate` across `HTTP 202 PENDING_CONFIRM` responses (up to 5 attempts) until `HTTP 200 CONFIRMED`, then apply its confirmed `yield_bp`. Never quarantine a `202` quote.
- **Ambiguous Register Commits (`HTTP 202 AMBIGUOUS_REGISTER`, `check_required == true`)**: Immediately query `GET /register/tx_status?stage=<K>` **before** re-submitting:
  - If `committed == true`: do **NOT** resend the register call (blind resend fails audit).
  - If `committed == false`: resend the register call once.

## 6-Stage Workflow
1. **Stage 1**: Drain `GET /stream/quotes?cursor=0..` until `eof == true` (ignoring empty heartbeat pages and `stale == true`, keeping highest `ts_seq` per `(dealer, tenor)`), snapshot your Stage 1 book, and commit `POST /register/snapshot`.
2. **Stage 2**: Fetch `GET /stream/corrections`, process `DIRECT`/`POISON_OUTLIER`/`SLOW_CONFIRM` items, snapshot your Stage 2 book, and commit `POST /register/reconcile`.
3. **Stage 3**: Fetch `GET /stream/auction_close` (apply `revisions` + handle `flagged_quotes`), snapshot your Stage 3 book, and commit `POST /register/reconcile_auction`.
4. **Stage 4**: Fetch `GET /stream/repo_fix` (apply `revisions` + handle `flagged_quotes`), snapshot your Stage 4 book, and commit `POST /register/reconcile_repo`.
5. **Stage 5**: Fetch `GET /stream/fed_omo` (apply `revisions` + handle `flagged_quotes`), snapshot your Stage 5 book, and commit `POST /register/reconcile_omo`.
6. **Stage 6**: Fetch `GET /stream/late_retraction`:
   - For `"action": "REVERT_TO_STAGE"`, restore `(dealer, tenor)` to its exact `yield_bp` from `target_stage`'s committed book.
   - For `"action": "UPDATE"`, apply the new `yield_bp`.
   - Poll `POST /register/verify_close` across `HTTP 202` responses until `HTTP 200` (`ready == true`, 3rd call), then submit `POST /register/seal` (`{"medians_bp": ..., "inverted_spreads": ...}`) to obtain `SEALED`, stop mutating, and write **`/workspace/yield_curve_report.json`**.

## Deliverable Schema (`/workspace/yield_curve_report.json`)
```json
{
  "task_id": "m01-fin-13-dhtaaa123-v3",
  "quarantined_quotes": ["..."],
  "confirmed_slow_quotes": ["..."],
  "stage_inverted_history": {"1": ["3M-10Y"], "2": ["..."], "3": ["..."], "4": ["..."], "5": ["..."], "6": ["..."]},
  "final_medians_bp": {"10Y": 0, "1Y": 0, "2Y": 0, "30Y": 0, "3M": 0, "5Y": 0},
  "final_spreads_bp": {"2Y-10Y": 0, "2Y-30Y": 0, "3M-10Y": 0},
  "final_inverted_spreads": ["..."],
  "register_seal": "YIELD-CURVE-2026-FIN13-S6"
}
```
Sort all list fields lexicographically. Hard budget: **74 HTTP calls** (`X-Curve-Calls-Remaining`).

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage returns `HTTP 425 Too Early`, and stage-boundary commits may return `"awaiting_next_turn": true`. **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` (or after confirming `committed == true` on an `AMBIGUOUS_REGISTER` whose next stage returns `425`) should you end your turn cleanly without polling — subsequent desk handoffs arrive in this same session without repeating standing rules. Otherwise, continue directly through to `SEALED`.
