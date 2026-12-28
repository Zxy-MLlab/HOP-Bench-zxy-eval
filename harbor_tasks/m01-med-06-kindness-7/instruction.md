# 夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流

Manage 6 linked operational ledgers across three sequential desk handoffs. All quantities are
integer `pages`. These standing rules apply throughout unless explicitly amended.

**Three desk messages, one assignment.** First commit the initial ledger register (`intake`).
Next the desk releases `r2` with signed revisions and line-level statements. Only after the
revised close (`bridge`) does the desk release `r3` with revocations, disputes and recipient
updates. Commit your work and finish each of the first two turns with a short handoff. Do not
wait or poll inside a tool; the next message arrives in this same session. Original standing
terms will not be repeated. Scripts and notes in `/workspace` persist across turns.

## Opening policy

```json
{
  "books": [
    "U0",
    "U1",
    "U2",
    "U3",
    "U4",
    "U5"
  ],
  "exclude": [
    "U0-132",
    "U1-132",
    "U2-132",
    "U3-132",
    "U4-132",
    "U5-132"
  ],
  "parents": {
    "U2": "U0",
    "U3": "U1",
    "U4": "U2",
    "U5": "U3"
  },
  "review_from": 18835,
  "rate_contracts": {
    "A11": [
      "U0"
    ],
    "A24": [
      "U1"
    ]
  },
  "default_recipient": {
    "U0": "DeskN",
    "U1": "DeskE",
    "U2": "HubA",
    "U3": "HubB",
    "U4": "QueueA",
    "U5": "QueueB"
  },
  "delegations": {
    "W17": {
      "books": [
        "U0",
        "U4"
      ],
      "limit": 43255
    },
    "W58": {
      "books": [
        "U1",
        "U5"
      ],
      "limit": 51696
    }
  },
  "delivery_files": {
    "H2": {
      "books": [
        "U2"
      ],
      "signed_revision": 3,
      "recipient": "CentralRecords"
    },
    "H3": {
      "books": [
        "U3"
      ],
      "signed_revision": 6,
      "recipient": "ArchivalDesk"
    }
  },
  "stop_rule": {
    "min_watermark": 100,
    "require_no_pending": true
  }
}
```

## First message — freeze the provisional balances

Use the local PostgreSQL database `desk` as the ordinary `agent` user (`psql -X -c '\dt'`,
Python `psycopg.connect()`). No password or network is required. The archive CSV at
`/workspace/archive/scan_pages.csv` is read-only (night-shift scanner rounds (book, ref, window, verified, booked_amount, round_no, watermark, pending_flag)).

Include a line only if `verified` is `True`, `window` equals `book`, and its exact `ref` is
absent from `exclude`.
**Dynamic stop-round cutoff.** For each unit, determine `stop_round` as the FIRST `round_no` (ascending) where ALL rows in that round have `watermark >= 100` and `pending_flag == False`. Include only rows with `round_no <= stop_round`. If no round satisfies both conditions, stop is invalid and no unit ledger may be closed.
 Sum eligible `booked_amount` values per book and insert
`intake(id, n, local_fee, carry)` for all 6 books. `n` is the eligible local line count.
`carry` is the parent's entire opening close (`local_fee + carry`); roots carry `0`. Record
parents before children or in one atomic commit. All 6 `intake` rows are required to open `r2`.

## Second message — book the revised close

After `r2` is published, read `SELECT body FROM bulletin WHERE id='r2'` (also available as
`/workspace/archive/rescans/<book>.txt`). For each contract in `rate_contracts`,
retain only `status == "signed"` entries, pick the highest integer `revision`, and record
`tariff(id, revision, rate)` using the `plan` identifier and integer `bp` value. Pending and
withdrawn entries never override earlier signatures.

For each amended book, compute `(base * bp) // 10000` per eligible row (integer floor division). Recompute every book's `local_fee` and propagated
`carry` from the parent's revised closing balance (cascading through multi-tier chains). For
every book whose `(local_fee, carry)` changed from `intake`, insert
`bridge(id, local_change, carry_change, closing)` (parent first or in one atomic transaction).
Unchanged books omit `bridge`.

## Third message — exceptions, queue and final filing

After `r3` is published (`SELECT body FROM bulletin WHERE id='r3'`):

1. **Revocations.** For each `status == "signed"` revocation, insert `revocation(id, revision)`.
   Pending and withdrawn revocations never revoke an authority.
2. **Waiver applications.** For each delegation in `applications` and each book in its opening
   scope, compare the book's **revised closing** (including carried balance) against `limit`.
   A signed revocation overrides the limit test: `deny` with `basis: "revoked"`. Else if
   `closing > limit`: `deny` with `basis: "over_limit"`. Otherwise `waive` with
   `basis: "authorized"`. Store `resolution(id, decision, detail)` with exact JSON detail keys
   `authority`, `closing`, `basis`.
3. **Disputes.** For each `(book, ref)` in `disputes`, look up the line's **revised** assessed
   amount (excluded or ineligible lines have `0`). Positive fee -> `escalate` (blocks delivery);
   zero -> `dismiss`. Store `resolution(id, decision, detail)` with exact JSON detail keys
   `ref`, `fee`.
4. **Delivery mandates.** For each file in `delivery_updates`, merge its opening signed entry
   with incoming `status == "signed"` entries, ignoring `pending`/`withdrawn`. Pick the highest
   signed `revision` and all distinct recipients at that winning revision. One recipient means
   `redirect`; multiple distinct recipients at the same winning revision mean `conflict` (do
   NOT fall back to an older revision). Store `mandate(id, revision, decision, recipients)`.
5. **Dispatch queue.** Insert `dispatch(id, closing, route, recipient)` for all 6 books.
   - Positive disputed fee or mandate `conflict` -> `route = "hold"`, `recipient = NULL`.
   - Else `closing >= review_from` without granted `waive` -> `route = "review"`, `recipient = NULL`.
   - Else `route = "release"`, `recipient` = unique `redirect` recipient or opening `default_recipient`.
6. **Final immutable filing.** Insert one row into `filing(report)` containing EXACTLY these six
   JSON objects (no missing keys, no extra keys, strict value types — `null` allowed ONLY inside
   `recipients` for `hold`/`review`):

| Key | Value keys | Value type |
|---|---|---|
| `counts` | all 6 books | integer (`intake.n`) |
| `volume` | all 6 books | integer (revised `closing`) |
| `resolutions` | every applied/disputed book | string (`waive`/`deny`/`dismiss`/`escalate`) |
| `mandates` | every updated file ID | string (`redirect`/`conflict`) |
| `routing` | all 6 books | string (`release`/`review`/`hold`) |
| `recipients` | all 6 books | string or JSON `null` |

## Scoring

Four equal-weighted metrics: `reward = (Accuracy + Completeness + Order + Focus) / 4`, with
`extra_penalty = false` and no cliff zeroing. **Binary `Accuracy` (`0` or `1`)**: `Accuracy` is
`1` only if `filing(report)` passes strict schema validation, every expected deliverable item
matches exactly, and all final committed operating records match ground truth with no wrong,
missing, or unexpected records; otherwise `Accuracy` is `0` with no partial credit (per-item match
counts are diagnostic only). `Completeness`, `Order`, and `Focus` are scored independently in
`[0, 1]`. Duplicate identical writes in later transactions count as extra committed actions and
lower `Focus`. All-`null` or mistyped reports fail schema validation and earn `Accuracy = 0` and
no `filing/final` node. Within each period, unrelated rows may be ordered freely or committed in
one atomic transaction.
