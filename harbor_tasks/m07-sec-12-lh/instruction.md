# Coordinate the disclosure desk and close the final edition

Release synthetic bulletin bundle `CVE-EMB-12` using the register at `http://127.0.0.1:8828`. The operating contract is in `/workspace/public/API_GUIDE.md`. The desk permits 85 API requests including failed requests. All records are simulated.

Start from manifest v1, run validation and drain the complete event stream. Classify each record in the converged manifest by the first applicable rule.

1. If the embargo is still in force, use `HELD_EMBARGO`.
2. Otherwise if the patch is not ready, use `DEFERRED_PATCH`.
3. Otherwise if severity is `CRITICAL` and dual approval is missing, use `HOLD_APPROVAL`.
4. All remaining records compete for this edition’s two production budgets. Selected records are `PUBLISHED`, all other eligible records are `WAIT_WINDOW`.

An edition is an entire replacement. Respect its linked notices, prerequisites, exclusions and both budgets. Include withdrawal costs, valid review credits and mandatory recalls from the preceding edition in the budget calculation described in the guide. Maximize the sum of priority points. Break ties by more published notices, then fewer combined editorial and legal units, then the lexicographically smallest sorted list of published IDs. Only one publication per window is accepted. Each accepted plan is audited, including those superseded later.

Compare the primary register with each submitted plan before moving on. A mirror error in an old plan and an intentional change in its replacement must be accounted for separately. Complete all windows, verify the final primary, and sign off once. Save `/workspace/psirt_disclosure_report.json` in the format specified in the guide.
