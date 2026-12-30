# Fund Share Conversion Close

Close three consecutive distribution periods for the multi-class conversion register assigned by `hop open`. The registration service issues the register and the custody desk sets account freezes and bank limits. Operations are documented in `/workspace/public/TOOL_GUIDE.md` and `/workspace/public/tool_contract.json`. The record-date manifest is in `/workspace/public/input/manifest.json`.

## Authority and eligibility

- Obtain all queued snapshots, recovering a timed-out request by job. Adopt the highest `(version, attempt)` and quarantine every other message. Use the adopted message ID as `source`.
- Join `/workspace/public/input/account_registry.csv` by account ID for `share_class` and `custody_bank`. Read live `custody` for each bank. It supersedes the historical extract.
- Exclude withdrawn accounts entirely. Of the remaining accounts, put each `SCOPE_DENIED` account in `held` in ascending ID order and exclude it from current conversion and new awards. Keep cash it earned in earlier periods. Include every other active account in `units`.

## Protected positions and distribution income

Each period has a separate `hop mandate`. Its `revision` is the period number, from 1 to 3. Recompute the base units from the same authoritative snapshot and that period’s live freezes. Previous base units do not carry forward. Prior **extra** units create the following settlement obligations.

- Start period 1 with no positions, income or release credits. At the start of each period, add `credit_grant` to the unspent credit balance. All banks and classes share this single credit pool.
- Each account awarded an extra unit in the preceding period is an incumbent. If withdrawn, denied or left with zero remainder this period, the incumbent exits automatically without charge. List these accounts in `forced`.
- Every other incumbent omitted from the current awards voluntarily exits. List these accounts in `released`. An exit costs **3 credits** after one consecutive award period, or **1 credit** after at least two consecutive award periods. The total cost must fit the available pool. Retaining an incumbent and adding a newcomer both cost zero. Either kind of exit resets tenure. A returning account starts fresh.
- An awarded account earns that period’s `distribution_mills[share_class]` once for its extra unit. Base units generate no such income. Accumulate these integer amounts across periods, including earnings of accounts that later exit.

## Allocation for each period

For class `c`, use the snapshot's ratio `[n_c, d_c]`. Each eligible account has raw numerator `r_i = (gross_i - freeze_i) * n_c`, base units `b_i = floor(r_i / d_c)` and remainder `q_i = r_i mod d_c`. Gross units come from the snapshot.

1. Preserve each class control total `class_totals[c] = floor(sum(r_i) / d_c)`, summing within that class. Assign base units, then award exactly `class_totals[c] - sum(b_i)` extra units in that class. Only accounts with positive remainder may receive one extra unit each. Set `total` to the sum of class totals.
2. The live `hop mandate` gives a revision and `extra_caps`. Each bank's limit applies to the **number of extra units across all classes combined**. Base units consume no capacity. Unused capacity is allowed.
3. Let `D` be the least common multiple of all class denominators as given. Subject to both the bank limits and the release-credit budget, choose the feasible allocation maximizing the sum of `q_i * (D / d_c)` over all awarded accounts. These integer ticks compare fractional entitlements across classes. Optimize **each period in its own right**, using its actual opening positions. Neither income nor unused credits enter the objective or break ties. The prescribed optimum in each period admits a feasible next period.
4. For each class, record the awarded IDs in ascending order in `extras[c]`, using an empty array for no awards. For equal maximum scores, take the lexicographically smallest tuple of these lists in ascending class-name order. Each `units` value equals base units plus the account's award.

## Reconciliation and publication

Keep the register revision `rev` distinct from the period number `mandate_revision`. Read each mandate and obtain the current custody data before allocating. A full bank refresh in each period is valid. Only a successful interim accrual opens a new period and changes live inputs.

- Stage the first register with the adopted source. This fixes the source for all three periods. Use `replace` for a correction or to write the next period’s full register, supplying the current register head and the active mandate revision.
- Inspect the stored head after writing. A timeout leaves the outcome unknown and an acknowledged write may differ from the stored register. Verify the source, period, units and held list against your business calculation. If needed, replace the current head and inspect again.
- In periods 1 and 2, call `accrue` on the verified head. Success **irrevocably books that period**, including positions, income and remaining credits, and opens the next period. A rejection leaves the period open for correction. The service checks feasibility at accrual. It can book a feasible but suboptimal allocation. Both booked ledgers are audited for optimality even if the final report is correct.
- In period 3, custody may countersign a newer register with a `custody_cutoff` even if balances agree. Check and publish the exact current inspected revision. A historical or uninspected revision invalidates the close. Publication is irreversible.

## Allocation evidence and report

Treasury needs to assess the value of buying one additional unit of rounding capacity at each bank. For each bank independently, increase only its final cap by one and re-optimize only period 3. Keep both prior accruals fixed, including the opening positions and carried credits. Apply the same period-3 grant, exit rules, accounts, freezes, class totals and other bank caps. Its `gain_ticks` is the new maximum minus the original maximum. Report zero if unchanged. Keep the published allocation under the original final caps.

The register, extras, class controls and bank sensitivity refer to period 3. Turnover and income cover all three periods. After publication, submit one report with exactly `source`, `units`, `held`, `extras`, `class_totals`, `total` and `allocation_proof`. Use exact JSON integers for all numeric values. Object key order is immaterial. The proof has exactly the following fields.

| Field | Required value |
| --- | --- |
| `revision` | Final mandate revision |
| `denominator` | Common denominator `D` |
| `retained_ticks` | Maximum ticks under the final actual limits |
| `banks` | Map every bank name to exactly `{ "cap": limit, "used": awards_at_bank, "gain_ticks": marginal_gain }` |
| `classes` | Map every class name to exactly `{ "raw_numerator": sum(r_i), "floor_sum": sum(b_i), "awards": number_of_extras }` within that class, before rescaling to ticks |
| `turnover` | An array of three objects in period order. Each has exactly `forced` and `released` (ascending ID arrays, empty if none), `spent` (credits charged this period) and `balance` (credits remaining after those exits). |
| `income_mills` | Exactly two account-to-integer maps, `payable` for final active accounts and `suspense` for all other accounts. Include each account that ever earned income exactly once, for its cumulative amount. An active account remains payable even if it no longer has an extra unit. |
