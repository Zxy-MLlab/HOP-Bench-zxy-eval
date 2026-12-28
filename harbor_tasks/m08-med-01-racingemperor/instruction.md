# Three-hospital readmission review

Reconcile the eight index discharges in public/input/manifest.json. Use hop get_turn_package '{"turn_num":1}' and the public/TOOL_GUIDE.md protocol. Load all twelve packages sequentially. Preserve your working history across the runner's turn-7 checkpoint and resume the same native session at turn 8. The service can resume independently of the Harness.

Use these exercise rules. Count a qualifying encounter once regardless of duplicate claim lines. A readmission is Y if at least one eligible encounter falls on days 1 through 30 inclusive after the final transfer discharge. Use the original index hospital for any site rule or count. Exclude only an applicable planned admission. Pending identity overrides all other decisions with HOLD and is outside the denominator. Otherwise use N when no encounter qualifies.

Record the baseline before handoff. Match each incoming revision to the previous saved snapshot before appending. Apply each batch's most recent source revision and append every affected record with its previous decision, including evidence changes that leave the verdict intact. Preserve sealed reviews. Follow explicit policy scope and authoritative history. Reuse accepted receipts. Publish the final registry, verify the persisted sequence and reconcile the hospital totals.
