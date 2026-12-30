# Local mesh rollout contract

Use `mesh-pub` with the following subcommands. This exercise uses synthetic inventory records and simulated handshake results.

## Approval and publication

Read `charter` and `policy-bundle` before `validate-trust --revision REV --trust-domain DOMAIN --sha256 POLICY_SHA256`. The charter identifies the change and the required mode. Read `namespaces` for the rollout inventory before planning. With trust validated, use `compile-plan --payload '{"policy_revision":"REV","namespace_ids":["ID", "..."]}'` for the full inventory, then `apply --revision REV` once. An apply acknowledgement covers dispatch only.

## Reconciliation

`drift-readback` returns the complete `namespaces` map keyed by namespace ID. Compare each `active_revision` and `mtls_mode` with the approved change. A sidecar in a different cluster may revert while a repair commits. After every repair, take a new full readback, including namespaces previously observed on target.

For a current mismatch, `sidecar-diag --ns ID` returns the local dispatch reference in `diagnostic.resync_token`. Pass that reference to `resync --ns ID --revision REV --token REF`. It is valid only for the diagnosed discrepancy. Skip repair for a converged inventory.

## Continuity desk

For each distinct `posting` from `drift-readback`, prepare one journal entry. Posting 1 follows apply. Each repair increments it by one. Reading the same posting twice does not consume additional capacity. Include the final posting even when no repair was needed. Use `charter.review_policy` and the original `namespaces` inventory for all calculations.

1. A namespace differs if either its revision or its mode disagrees with the charter. The affected set is the union of differing namespaces and their direct subscribers from `subscribers`. Missing lists are empty. Do not expand transitively. A namespace counts once even if several reasons apply.
2. Each held workload costs its tier's `unit_cost` in review points, charged against both `capacity` and its own cluster limit. Start with no holds. Release all holds for namespaces leaving the affected set. Retain every existing hold for continuing namespaces before assigning new ones. Affected namespaces request their full `workloads` count including retained holds.
3. Top up affected namespaces in tier order critical, high, standard, breaking ties by ascending namespace ID. Grant each as many whole workloads as both remaining point budgets allow. Skip unaffordable units and continue. Unused points do not accumulate across postings.
4. File an array in increasing posting order. Each entry has exactly `posting` (integer), `holds` (affected IDs only to held workload counts, including zero), and `clusters` (all cluster IDs to four-element arrays). Each array is **in points**, ordered as [ending holds, additions, releases, unmet demand]. Additions and releases are gross changes per namespace since the preceding posting, summed separately in its cluster. Unmet demand covers only currently affected workloads. Use nonnegative JSON integers. The clean posting has empty holds and releases all preceding holds.

## Closure

After comparing the latest complete inventory and confirming every row is current, run `handshake-check`. Obtain the attestation from `signoff-gate` and commit once with `seal --attestation-hash HASH --journal @journal.json`. The journal file contains the array itself. Inline JSON is also accepted. Invalid structure can be corrected before acceptance. A sealed rollout accepts no further writes. The audit independently checks the signed figures against each posting and against your report. Any discrepancy fails task accuracy.
