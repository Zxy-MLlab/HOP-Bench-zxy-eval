================================================================================
SOVEREIGN WEALTH FUND — EXTERNAL MANAGER FEE-REBATE AUDIT DIRECTIVE
================================================================================
TO:          Fee-Rebate Compliance Officer
FROM:        Investment Operations & Side-Letter Oversight Committee
TOOLING:     /usr/local/bin/swf-stream  (reference: /workspace/public/SWF_STREAM_GUIDE.md)
OUTPUT FILE: /workspace/swf_fee_rebate_audit.json
================================================================================

1. BACKGROUND & AUDIT MANDATE
The Sovereign Wealth Fund allocates capital across eight external asset managers
(MGR-01 through MGR-08), each governed by a Most-Favored-Nation (MFN) fee-rebate
side letter. Across the fiscal year, four high-volume oversight periods (P1, P2,
P3, and P4) emit routine custody verifications interspersed with binding MFN
notices that alter assets under management, rebate basis points, mandate status,
or soft-dollar clawback deductions. Because the cumulative telemetry exceeds
300 KB, you must retain every binding notice accurately through final sign-off.

2. REQUIRED WORKFLOW
Step A — Retrieve Baseline Roster:
  Execute `swf-stream managers` to load each manager's `manager_id`, `mandate`,
  `aum_m` (USD millions), `rebate_bps` (integer basis points), and `clawback_usd`.

Step B — Replay Chronological Oversight Streams:
  Execute `swf-stream period P1`, `swf-stream period P2`, `swf-stream period P3`,
  and `swf-stream period P4` in strict ascending order. Filter for every record
  with `classification == "SWF_BINDING_MFN"` and apply its directive:
    * `MFN_STEPUP`          -> increment `rebate_bps` by `delta_bps`
    * `AUM_REDEMPTION`      -> adjust `aum_m` by `delta_aum_m`
    * `MANDATE_TERMINATED`  -> move manager to `terminated_managers` (excluded)
    * `CLAWBACK_ASSESS`     -> add `clawback_usd` deduction to that manager

Step C — Hurdle Verification & Final Certification:
  For every eligible (non-terminated) manager:
    gross_rebate_usd(m) = aum_m * rebate_bps * 100
    net_rebate_usd(m)   = gross_rebate_usd(m) - clawback_usd
  First submit the aggregate gross rebate via:
    `swf-stream verify-hurdles --eligible <SORTED_CSV> --gross-rebate-usd <INT>`
  Record the returned `ticket`, then finalize certification via:
    `swf-stream certify --ticket <TICKET> --net-rebate-usd <INT>`
  Record the returned `seal`.

3. DELIVERABLE SPECIFICATION
Write `/workspace/swf_fee_rebate_audit.json` containing the exact JSON keys:
  - `task_id`: `"m04-fin-12-lh"`
  - `eligible_managers`: sorted list of surviving manager IDs
  - `terminated_managers`: sorted list of terminated manager IDs
  - `net_rebate_by_manager_usd`: object mapping each eligible `manager_id` to its integer net rebate in USD
  - `gross_rebate_usd`: integer sum of gross rebates across eligible managers
  - `net_rebate_usd`: integer sum of net rebates across eligible managers
  - `ticket`: string returned by `verify-hurdles`
  - `seal`: string returned by `certify`
