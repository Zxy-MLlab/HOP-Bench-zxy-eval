# Dispatch accessible transport for the discharge desk

Act as the transport coordinator for a single discharge window. Reserve vans for the current jobs, lodge the dispatch and notify changes. Bed management and the carrier each take custody of a manifest and may send revised requirements back. The duty office needs **all three** accurate snapshots, ending with a released dispatch. All data are synthetic operational records. Clinical and vehicle requirements have already been determined.

## Decision policy

Use the latest full board. Each job may receive one van or be waitlisted. Each van can serve at most one job in this window. Use a van only when its modes include the required need and its fees include the job's zone. Charge the listed zone fee once. Spend no more than the current board budget. Compute benefit as the sum of assigned job values.

Compare feasible plans in this strict order.

1. Maximise total benefit, then maximise the number assigned.
2. Minimise reassignments for jobs present on both boards. Compare with the immediately preceding submission. Any change of van, including to or from waitlist, counts once. A forced change also counts. There is no reassignment term on the first board.
3. Minimise total expense.
4. For exact ties, in ascending job ID order choose the lexicographically smallest van vector, comparing case-sensitive IDs, with waitlist after all van IDs.

Notify everyone whose actual transport booking changed since your previous submission. For this notification list, compare the union of the old and new job IDs. Treat absent jobs and waitlisted jobs as having no van. Include a cancelled job if its old van reservation is being withdrawn. Initially there are no reservations. Use each affected job ID once, sorted ascending.

## Service and handoff

Use the local `hop` command with a named JSON object, or Python `from api import call` and `call("board")`, `call("stage", **packet)`, etc. Scripts and batch calculation are welcome. Use the public workspace and API only. Do not inspect private service state, logs, tests or solutions.

- `hop board '{}'` opens the work and returns the current version, budget, jobs, vans, bulletin and all previously staged packets. Re-open after any returned handoff to see the complete replacement board.
- `hop stage '{"version":0,"dispatch":{"EX1":"V1","EX2":null},"expense":5,"benefit":10,"notify":["EX1"]}'` illustrates the format with fictional IDs. Supply exactly those five fields, every current job once, no removed jobs, JSON null for waitlist and integers for version and totals. Check accepted=true. An accepted stage is immutable even if your calculation was wrong. Correct a rejected request without duplicating an accepted one. Each version replaces the entire dispatch.
- For an integrated client, hand the staged version to the parent by **ending your current turn** with a brief handoff message. The completion extension attempts release. If feedback returns work, read the updated board and submit the revised plan. An explicit `hop release '{}'` is also supported, including for standalone or scripted clients. It delivers the staged packet once. With no pending staged packet, it only reports status. No polling is needed.
- Bed management receives version 0, the carrier receives version 1, and the duty office receives version 2. A release transfers custody. It does not check the optimisation or arithmetic. Only custody of version 2 in the dispatch outbox closes the job. `hop completion '{}'` is a read-only check of pending work, recorded custody receipts, board version, staging status and readiness. Never claim release merely because staging succeeded.

Only persisted records determine the result. All three correct packets and final delivery are required for binary accuracy. Completion, direct order and focus are scored independently, each worth the same 25% as accuracy. Each opening, staging and custody milestone is counted once. Failed or duplicate submissions are ineffective actions. Read-only refreshes and checks are free.
