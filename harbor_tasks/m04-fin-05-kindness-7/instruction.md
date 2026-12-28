# Close eight linked fee statements

The fee desk needs an initial register, a revised close, exception decisions and
an internal statement queue. Each book is a period statement. Amounts are integer
cents. These standing rules apply throughout unless explicitly amended.

**Three desk messages, one assignment.** First register the fees already booked.
Next the clearing desk sends the signed pricing changes and transaction bases.
Only after the revised close does the release desk send the waiver applications,
disputes and delivery changes. Commit your work and finish each of the first two
turns with a short handoff, including any working notes you need. Do not wait or
poll in a tool. The desk sends the next message in this session. Original terms
will not be repeated. Scripts and notes in the workspace persist across turns.

## Opening policy

```json
{
  "books": [
    "Q0",
    "Q1",
    "Q2",
    "Q3",
    "Q4",
    "Q5",
    "Q6",
    "Q7"
  ],
  "exclude": [
    "Q0-132",
    "Q1-132",
    "Q2-132",
    "Q3-132",
    "Q4-131",
    "Q5-131",
    "Q6-131",
    "Q7-131"
  ],
  "parents": {
    "Q4": "Q2",
    "Q5": "Q0",
    "Q6": "Q3",
    "Q7": "Q1"
  },
  "review_from": 17000,
  "rate_contracts": {
    "P11": [
      "Q0",
      "Q1"
    ],
    "P27": [
      "Q2",
      "Q3"
    ]
  },
  "default_recipient": {
    "Q0": "Arbor",
    "Q1": "Elm",
    "Q2": "Birch",
    "Q3": "Linden",
    "Q4": "Cedar",
    "Q5": "Ash",
    "Q6": "Pine",
    "Q7": "Maple"
  },
  "delegations": {
    "T31": {
      "books": [
        "Q0",
        "Q5"
      ],
      "limit": 22000
    },
    "T88": {
      "books": [
        "Q1",
        "Q7"
      ],
      "limit": 35000
    }
  },
  "delivery_files": {
    "M2": {
      "books": [
        "Q2",
        "Q4"
      ],
      "signed_revision": 3,
      "recipient": "Cypress"
    },
    "M3": {
      "books": [
        "Q3",
        "Q6"
      ],
      "signed_revision": 6,
      "recipient": "Juniper"
    }
  }
}
```

## First message — freeze the provisional balances

Use the local PostgreSQL database as the ordinary agent account. Inspect tables
with `psql -X -c '\dt'` and `psql -X -c '\d intake'`. Python can use
`psycopg.connect()`. No password or network is needed. The CSV is read-only.
Scripts, local notes, temporary tables and the scratch schema are available.
Use /workspace for scripts and scratch for persistent SQL work tables. The
public schema holds the desk registers and cannot be used to create tables.
For example, in a Python script the following reads the posted intake register.
A connection block commits normal writes on exit. Use SQL placeholders for data.

    import csv, psycopg
    with open('/workspace/archive/postings.csv') as src:
        ledger = list(csv.DictReader(src))
    with psycopg.connect() as db:
        registered = db.execute('select * from intake order by id').fetchall()
    print(registered)

Each later handoff includes the empty form's column names. Preserve the terms
and decisions you need in your handoff or notes. A successful script that
prints nothing can be checked by querying the register in a new connection.

Use the synthetic debit ledger at /workspace/archive/postings.csv. Its booked_fee
is the fee already assessed on one line, not the principal. Include a posting
only if posted is True, quarter equals book and its exact ref is absent from
exclude. Sum the eligible booked_fee values. Enter intake(id,n,local_fee,carry)
for all eight books. Use the book as id, count only eligible local lines and
carry the parent's entire opening close (local fee plus carry). Roots carry zero.
Record parents before their children or in one atomic commit. Carry is a balance
brought forward, never a new charge.

Check the stored register and end this turn. The desk checks coverage only.
Eight entries are needed to open repricing. The register freezes at handoff,
including mistakes. A receipt for an attempted write is insufficient.

## Second message — book the revised close

The clearing desk sends r2 with tariffs and line-by-line clearing statements.
The text of each statement is also at /workspace/archive/clearing/<book>.txt
from this point on. Scripts can get the same data in one query via `SELECT body FROM bulletin WHERE id='r2'`.
For each repriced book, bases maps each posted current-period ref to its original
transaction principal in cents. The clearing desk has not applied our internal
exclusions. Join by exact ref and keep the opening eligibility rules. Do not
reverse a rounded booked fee to guess the principal.

**Pricing.** Apply only the highest signed revision of each changed contract to
the books in its original rate_contracts scope. Register it once as
tariff(id,revision,bp) with the contract ID. Pending and withdrawn proposals
have no effect. The contracts do not overlap. For each eligible repriced line
floor (bases[ref] × bp / 10000) before summing. Keep booked_fee for other lines
that are eligible. Use the revised parent's closing as carry, never reprice it
under the child's contract. Record bridge(id,local_change,carry_change,closing)
for each book whose local fee or carry changed. Changes are revised minus
opening cents. Entry requires the opening book, its effective tariff if
replaced, and any changed parent balance to be booked first or together.

Check the stored adjustments and end this turn. The pricing ledgers freeze at
this handoff, even if incomplete or wrong. Do not process exceptions or queue
statements yet. Leave enough information to continue the close.

## Third message — decide exceptions and release statements

Bulletin r3 contains the new revocations, applications, disputes and delivery
updates. Its identical database copy is available by id as above. The opening
policy supplies the scopes and historical instructions. A pricing contract,
a delegation and a delivery file have different scopes. Never extend one to
the books covered by another. A carried amount does not transfer its parent's
dispute, waiver, address or delivery status.

**Authority.** Each opening delegation permits waiving routine review, up to
its inclusive limit per statement. Register signed withdrawals in revocations
once as revocation(id,revision), keyed by authority. A pending withdrawal
does not cancel authority. Each ID in applications is a request for every
book in that delegation's opening scope. Answer each separately using its
booked revised closing, including carry. A signed revocation takes precedence
over the amount test. Record decision deny with basis revoked if revoked,
deny with basis over_limit if above the limit, otherwise waive with basis
authorized. Use resolution(id,decision,detail), keyed by book, with exactly
authority, closing and basis in the JSON detail. Any applicable revocation
must be recorded before or together with the affected answers.

**Disputes.** For every book in disputes, use the named original line and
its revised rate. An excluded or otherwise ineligible line has fee zero.
A positive fee requires escalate and blocks this book's delivery. Zero requires
dismiss and does not block delivery. Use resolution with the book ID and
exactly ref and fee in detail. Disputes and waiver applications do not overlap.
All resolutions require the book's effective balance to be recorded first
or in the same transaction. Resolve each request even if delivery is blocked
for another reason.

**Delivery.** A delivery file designates the same inbox for every statement
in its opening scope. Reconcile each file in delivery_updates once. Combine
its opening signed instruction with the incoming signed entries. Pending
and withdrawn proposals never cancel earlier signatures. Select the highest
signed revision and all its distinct recipients, regardless of arrival order.
Record mandate(id,revision,decision,recipients), keyed by file ID. Store the
recipients as a JSON array in any order, without duplicates. One destination
means redirect for all covered books. Multiple destinations at the winning
revision mean conflict for all of them. Do not fall back to an older address.

**Queue.** Create dispatch(id,closing,route,recipient) for every book after
or together with its effective balance, its resolution if requested, and
its reconciled delivery file if applicable. A positive disputed fee or
a mandate conflict requires hold. Otherwise a closing at or above review_from
requires review unless its waiver was granted. Release all remaining statements.
Only release carries a recipient. Use the unique effective redirect, otherwise
the book's default_recipient. For hold and review use SQL NULL. The queue is
internal and delivers statements, never a second debit of the carried balance.

**File once.** After all eight queue entries, optionally in the same transaction,
use `INSERT INTO filing(report) VALUES (...::jsonb)` or a bound
`psycopg.types.json.Jsonb(report)`. Commit and verify the row. The report must
contain exactly these six JSON objects, with no missing or additional keys.

| Object | Keys | Value per key |
|---|---|---|
| counts | every book | eligible local line count |
| volume | every book | revised closing in cents |
| resolutions | each book with a waiver application or dispute | decision string |
| mandates | each updated delivery file ID | redirect or conflict |
| routing | every book | release, review or hold |
| recipients | every book | final recipient string or explicit JSON null |

The bulletins and filing are immutable. Filing freezes the queue. Working
records permit INSERT, UPDATE and DELETE within their period, with stable
primary keys. Incorrect decisions can be committed. Unrelated work may be
reordered within each period. Prerequisites in the same period can be committed
atomically with their effects.

## What counts

The four metrics have equal weight. Task accuracy is 1 only for one exact
filing supported by all correct effective operating records, including the
initial register, rates, adjustments, decisions and statement queue. It is 0
for any wrong, missing or extra delivery, including a missing explicit null.
The order of names in a mandate's recipient set is immaterial. A structurally
complete filing earns the filing action even if individual values are wrong.

Completion counts correct retained business actions. Order checks direct
dependencies between correct actions, accepting one atomic commit. Focus
counts useful retained actions among committed actions. The last effect per
key per transaction counts once. A later correction or an identical rewrite
does not erase the earlier committed action. Reads, notes, rejected writes
and rollbacks do not count. An empty denominator scores zero. No other
penalties apply.
