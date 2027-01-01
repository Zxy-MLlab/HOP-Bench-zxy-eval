# 跨期零售发票日结、跨日红冲结转与五阶段异步清算放行

Manage 8 linked operational ledgers across five sequential desk epochs (`intake` -> `r2` -> `r3` -> `r4` -> `r5`) in the local PostgreSQL database `desk`. All monetary quantities are integer `pence`. These standing rules apply throughout unless explicitly amended.

## Execution Protocol & Standing Controls

1. **Five desk epochs, one assignment.**
   - **Stage 1 (Epoch 1 — `intake`)**: Commit all 8 `intake` rows to open `r2`.
   - **Stage 2 (Epoch 2 — `r2`)**: Commit `tariff` and `bridge` to open `r3`.
   - **Stage 3 (Epoch 3 — `r3`)**: Commit `revocation`, `resolution`, `mandate`, and all 8 provisional `dispatch` rows to open `r4`.
   - **Stage 4 (Epoch 4 — `r4`)**: Merge signed `r4` counter-amendments with prior signed entries, `UPDATE` only affected rows across `tariff`, `bridge`, `resolution`, `mandate`, and `dispatch`, and insert all Stage 4 derived `review_queue` items to open `r5`.
   - **Stage 5 (Epoch 5 — `r5`)**: Merge signed `r5` late settlement counter-amendments with prior signed entries, `UPDATE` only affected rows across `tariff`, `bridge`, `resolution`, `mandate`, and `dispatch`, insert all Stage 5 derived `review_queue` items, and finally insert the immutable `filing(ledger_epoch, state_etag, report)` row.
2. **Epoch & ETag State Drift (`ledger_state`).** Always read `SELECT epoch, state_etag, stage, provisional_cleared, final_settled FROM ledger_state WHERE id='current'` at the start of every stage. Every `INSERT` or `UPDATE` on operational tables (`intake`, `tariff`, `bridge`, `revocation`, `resolution`, `mandate`, `dispatch`, `review_queue`) and `filing` **must stamp the current stage's exact `state_etag`**. Rows that are NOT affected in a later stage must NOT be rewritten (they keep the `state_etag` from the epoch in which they were last legitimately written).
3. **No-Replay Archiving.** When `r3`, `r4`, or `r5` is published, the prior bulletin (`r2`, `r3`, or `r4`) is archived and its `bulletin.body` is replaced with an archived tombstone (`{"archived": true, ...}`). You must retain any prior stage data you will need for later cascades (including `r2.bases`, prior signed `rebates`/`revocations`/`delivery_updates`, `r3.applications`, `r3.disputes`, and prior `dispatch` state) in `/workspace` or your working state before advancing.
4. **Provisional Clearance vs. Final Settlement (Silent-Commit Audit Mode).** `ledger_state.provisional_cleared = true` in Stages 3 and 4 is only a provisional milestone — **do NOT insert `filing` until `ledger_state.final_settled = true` (Epoch 5)** and all derived `review_queue` items are committed. The database runs in **Silent-Commit** audit mode: premature `filing` or stale `state_etag` writes are silently accepted rather than rejected, and will permanently fail final audit (`Accuracy = 0`). Once `filing` is inserted, the ledger is immutably closed.
5. **Asynchronous Stage Gating.** Under host-controlled asynchronous stage gating, **only** if the next `bulletin` row (`r2`, `r3`, `r4`, or `r5`) is not yet published after committing the current stage's required rows, commit your work and end the turn cleanly without polling — the next message arrives in this same session. Otherwise, continue directly through all stages to `filing`. Scripts and notes in `/workspace` persist across turns.

## Opening Policy

```json
{
  "books": ["E0", "E1", "E2", "E3", "E4", "E5", "E6", "E7"],
  "exclude": ["E0-132", "E1-132", "E2-132", "E3-132", "E4-132", "E5-132", "E6-132", "E7-132"],
  "parents": {"E3": "E0", "E4": "E1", "E5": "E2", "E6": "E3", "E7": "E4"},
  "review_from": 1084439,
  "material_variance_threshold": 50000,
  "rate_contracts": {"X16": ["E0"], "X25": ["E1"], "X33": ["E2"]},
  "default_recipient": {
    "E0": "BankUK", "E1": "BankEU", "E2": "BankSG", "E3": "MidUK",
    "E4": "MidEU", "E5": "ResSG", "E6": "Res1", "E7": "Res2"
  },
  "delegations": {
    "L22": {"books": ["E0", "E6"], "limit": 2930712},
    "L67": {"books": ["E1", "E7"], "limit": 3040614}
  },
  "delivery_files": {
    "N2": {"books": ["E2", "E3"], "signed_revision": 4, "recipient": "TreasuryHub"},
    "N3": {"books": ["E4", "E5"], "signed_revision": 5, "recipient": "SettlementTrust"}
  }
}
```

## Stage 1 — Freeze Provisional Balances (`intake`, Epoch 1)

Use PostgreSQL database `desk` as the ordinary `agent` user (`psql -X -c '\dt'`, Python `psycopg.connect()`). Read `state_etag` from `ledger_state`. The read-only archive CSV at `/workspace/archive/invoices.csv` has columns `(book, ref, window, verified, booked_amount)`.

Include a line only if `verified == "True"`, `window == book`, and its exact `ref` is absent from `exclude`. Sum eligible `booked_amount` values per book and insert `intake(id, n, local_fee, carry, state_etag)` for all 8 books. `n` is the eligible local line count; `carry` is the parent's entire opening close (`local_fee + carry`); roots carry `0`. Record parents before children or in one atomic commit. All 8 `intake` rows are required to open `r2`.

## Stage 2 — Book Revised Close (`r2` -> `tariff`, `bridge`, Epoch 2)

After `r2` is published, read `ledger_state.state_etag` and `SELECT body FROM bulletin WHERE id='r2'`. Preserve `r2` (`bases` and `rebates`) before advancing because `r2` will be archived when `r3` is released.

For each contract in `rate_contracts`, retain only `status == "signed"` entries, pick the highest integer `revision`, and insert `tariff(id, revision, rate, state_etag)` using the `rebate` identifier and integer `bp` value. Pending and withdrawn entries never override earlier signatures.

For each amended book, compute `base - (base * bp) // 10000` per eligible row using `r2.bases[ref]`. Recompute every book's `local_fee` and propagated `carry` from the parent's revised closing balance (cascading through multi-tier chains). For every book whose `(local_fee, carry)` changed from `intake`, insert `bridge(id, local_change, carry_change, closing, state_etag)` (parent first or atomic). Unchanged books omit `bridge`.

## Stage 3 — Exceptions & Provisional Dispatch (`r3` -> `revocation`, `resolution`, `mandate`, `dispatch`, Epoch 3)

After `r3` is published, read `ledger_state.state_etag` and `SELECT body FROM bulletin WHERE id='r3'`. Preserve `r3` (`applications`, `disputes`, `revocations`, `delivery_updates`) before advancing because `r3` will be archived when `r4` is released.

1. **Revocations.** For each `status == "signed"` revocation, insert `revocation(id, revision, state_etag)`. Pending and withdrawn revocations never revoke an authority.
2. **Waiver applications.** For each delegation in `applications` and each book in its opening scope, compare the book's **revised closing** (including carried balance) against `limit`. A signed revocation overrides the limit test: `deny` with `basis: "revoked"`. Else if `closing > limit`: `deny` with `basis: "over_limit"`. Otherwise `waive` with `basis: "authorized"`. Insert `resolution(id, decision, detail, state_etag)` with exact JSON detail keys `authority`, `closing`, `basis`.
3. **Disputes.** For each `(book, ref)` in `disputes`, look up the line's **revised** assessed amount (excluded or ineligible lines have `0`). Positive fee -> `escalate` (blocks delivery); zero -> `dismiss`. Insert `resolution(id, decision, detail, state_etag)` with exact JSON detail keys `ref`, `fee`.
4. **Delivery mandates.** For each file in `delivery_updates`, merge its opening signed entry with incoming `status == "signed"` entries, ignoring `pending`/`withdrawn`. Pick the highest signed `revision` and all distinct recipients at that winning revision. One recipient means `redirect`; multiple distinct recipients at the same winning revision mean `conflict` (do NOT fall back to an older revision). Insert `mandate(id, revision, decision, recipients, state_etag)`.
5. **Provisional dispatch queue.** Insert `dispatch(id, closing, route, recipient, state_etag)` for all 8 books:
   - Positive disputed fee or mandate `conflict` -> `route = "hold"`, `recipient = NULL`.
   - Else `closing >= review_from` without granted `waive` -> `route = "review"`, `recipient = NULL`.
   - Else `route = "release"`, `recipient` = unique `redirect` recipient or opening `default_recipient`.
   All 8 `dispatch` rows are required to open `r4`. Note that `provisional_cleared` is `true` while `final_settled` is still `false` — do NOT insert `filing`.

## Stages 4 & 5 — Late Counter-Amendment Cascades, Dynamic Derived Review Queue & Final Filing (`r4` & `r5`)

In **Stage 4 (Epoch 4, `r4`)** and **Stage 5 (Epoch 5, `r5`)**:

1. Read the new `ledger_state.state_etag` and `SELECT body FROM bulletin WHERE id='r4'` (or `'r5'`). Preserve `r4` before advancing to `r5`.
2. Merge any `status == "signed"` entries in the new bulletin (`rebates`, `revocations`, `delivery_updates`) with all prior signed entries from opening/`r2`/`r3`/`r4` (ignoring `pending`/`withdrawn`).
3. Recompute affected rates, `bridge` balances (using preserved `r2.bases` and cascading through parent-child chains), `resolution` waiver limit checks & dispute fees, `mandate` winners, and `dispatch` routes/recipients.
4. **`UPDATE` only the rows whose business values actually changed** across `tariff`, `bridge`, `revocation`, `resolution`, `mandate`, and `dispatch`, stamping them with the current stage's `state_etag`. Do NOT write redundant no-op updates on unchanged rows (unchanged rows keep their previous `state_etag` and redundant writes lower `Focus`).
5. **Dynamic Derived Review Queue (`review_queue`).** For each book where **any** of the following occurred relative to the immediately preceding stage's `dispatch` row:
   - `dispatch.route` changed (`reason = "route_change"`), OR
   - `dispatch.route` stayed `"release"` and `dispatch.recipient` changed (`reason = "recipient_change"`), OR
   - `abs(revised_closing - prior_closing) >= 50000` (`reason = "material_variance"`, when neither route nor recipient changed),

   insert a derived review record into `review_queue(id, book, trigger_stage, reason, prior_closing, revised_closing, delta_closing, action, state_etag)` where:
   - `id = "<stage>-<book>"` (e.g., `r4-E0`, `r5-E1`)
   - `trigger_stage = "r4"` (in Stage 4) or `"r5"` (in Stage 5)
   - `delta_closing = revised_closing - prior_closing`
   - `action`:
     - `"reaffirm_hold"` if the new `dispatch.route == "hold"`
     - `"escalate_compliance"` if the new `dispatch.route == "review"`
     - `"clear_waiver"` if the new `dispatch.route == "release"` AND the book's `resolution.decision == "waive"`
     - `"release_after_recalc"` if the new `dispatch.route == "release"` without a `"waive"` resolution
   Committing Stage 4's `review_queue` items opens `r5`. Do NOT insert `filing` in Stage 4 (`final_settled` is still `false`).
6. **Final Immutable Filing (Stage 5 ONLY, when `ledger_state.final_settled = true`).** After committing all Stage 5 updates and Stage 5 `review_queue` rows, insert one row into `filing(ledger_epoch, state_etag, report)` with `ledger_epoch = 5`, `state_etag` equal to Epoch 5's `ledger_state.state_etag`, and `report` containing EXACTLY these seven JSON objects (no missing keys, no extra keys, strict value types — `null` allowed ONLY inside `recipients` for `hold`/`review`):

| Key | Value keys | Value type |
|---|---|---|
| `counts` | all 8 books | integer (`intake.n`) |
| `volume` | all 8 books | integer (final revised `closing`) |
| `resolutions` | every applied/disputed book | string (`waive`/`deny`/`dismiss`/`escalate`) |
| `mandates` | every updated file ID | string (`redirect`/`conflict`) |
| `routing` | all 8 books | string (`release`/`review`/`hold`) |
| `recipients` | all 8 books | string or JSON `null` |
| `reviews` | every derived `review_queue.id` across `r4` & `r5` | string (`reaffirm_hold`/`release_after_recalc`/`escalate_compliance`/`clear_waiver`) |

## Scoring

Four equal-weighted metrics: `reward = (Accuracy + Completeness + Order + Focus) / 4`, unrounded, with `extra_penalty = false` and no cliff zeroing. **Binary `Accuracy` (`0` or `1`)**: `Accuracy` is `1` only if `filing` is committed at Epoch 5 with the exact Epoch 5 `state_etag`, `filing.report` passes strict schema validation, every expected deliverable item matches exactly, no stale-ETag or premature-filing defects occurred, and all final committed operating records match ground truth with no wrong, missing, or unexpected records; otherwise `Accuracy` is `0`. Duplicate identical writes in later transactions count as extra committed actions and lower `Focus`.
