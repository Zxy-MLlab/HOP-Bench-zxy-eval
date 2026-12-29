MEMORANDUM — MUNICIPAL PUBLIC HEALTH COLD-CHAIN DISPATCH
========================================================
TO:       Pediatric Immunization Logistics Officer
FROM:     Office of Vaccine Operations
SUBJECT:  Multi-Round Cold-Chain Quota Rebalancing (VAX-PED-2026-Q4)
MANUAL:   /workspace/public/VAX_COLDCHAIN_GUIDE.md

Eight municipal clinics (`CLN-01` .. `CLN-08`) hold pediatric MMR/DTaP vaccine stock monitored by the local cold-chain daemon. Use the pre-installed zero-secret CLI `vax-loop` to quarantine recalled freezer-excursion lots and redistribute surplus doses across three gated allocation rounds until the daemon confirms full convergence.

CLI Usage Reference
-------------------
```bash
vax-loop campaign-info
vax-loop clinics
vax-loop excursions
vax-loop quarantine-lot --excursion EXC-R1-01
vax-loop rebalance --excursion EXC-R1-01 --from-clinic CLN-01 --to-clinic CLN-03 --doses 60
vax-loop advance
vax-loop verify-coldchain
vax-loop seal-quota
```

Operational Policy Clauses
--------------------------
Clause 1 (Baseline Inspection): Run `campaign-info` and `clinics` before quarantining any recalled lot.
Clause 2 (Gated Recall Rounds): Within each round, fetch `excursions`, call `quarantine-lot` for every reported temperature excursion, then run `rebalance` using the `donor_clinic`, `clinic_id`, and `spoiled_doses` reported by the alert.
Clause 3 (Convergence Requirement): Call `advance` at the end of each round. Round 2 and Round 3 freezer failures appear only after the prior round advances. Keep looping until `advance` outputs `"converged": true`. Stopping after Round 1 or Round 2 is a hard failure.
Clause 4 (Verification & Sealing): After convergence, run `verify-coldchain` (confirming `"ready_to_seal": true`) and execute `seal-quota` to lock clinic quotas and obtain `coldchain_digest`.
Clause 5 (Call Budget Discipline): Total `vax-loop` calls must not exceed 40. Do not issue unnecessary repeated queries.

Closing Deliverable
-------------------
Save the sealed quota manifest returned by `vax-loop seal-quota` to `/workspace/vaccine_quota_reconciliation.json`.
Required top-level fields: `campaign_id`, `rounds_completed`, `clinics_managed`, `rebalances_applied` (ordered by `round`, `excursion_id`), `final_inventory` (all 8 clinics with `target_doses`, `usable_doses`, `recalled_doses`), `converged` (`true`), and `coldchain_digest`.
