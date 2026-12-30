# Organ Transplant Cold-Ischemia 3-Team Handoff (`m08-med-04-kindness-7`)

You are the clinical transplant coordinator managing 8 active donor-recipient organ allocations (`ORG-401` through `ORG-408`) across 3 sequential clinical handoff teams:
1. `PROCUREMENT`
2. `COLD_TRANSPORT`
3. `IMPLANT`

The local transplant handoff service runs at `http://127.0.0.1:8978`. Full endpoint specifications and clinical transition formulas are documented in `/workspace/public/TRANSPLANT_HANDOFF_MANUAL.md`.

## Persistent Cross-Session Memory Constraints
- Each committed team handoff (`POST /api/transplant/handoff`) **wipes `/workspace/work/`** and **locks `GET /api/transplant/opening`** (`410 Gone` after `PROCUREMENT`).
- Every handoff must carry the exact `parent_digest` from the prior stage (`genesis_digest` for `PROCUREMENT`, then `PROCUREMENT`'s `handoff_digest` for `COLD_TRANSPORT`, then `COLD_TRANSPORT`'s `handoff_digest` for `IMPLANT`).
- Downstream teams (`COLD_TRANSPORT` and `IMPLANT`) must reload the prior team's persisted checkpoint via `GET /api/transplant/checkpoint/<PRIOR_TEAM>`.

## Required Workflow
1. Load the opening organ allocations (`GET /api/transplant/opening`) and record `genesis_digest` and each allocation's `max_cit_min`.
2. Fetch `PROCUREMENT` events (`GET /api/transplant/events/PROCUREMENT`), compute updated `cit_min`, `temp_c`, `viability`, and `status` for all 8 organs, and commit the `PROCUREMENT` handoff (`POST /api/transplant/handoff`).
3. Reload the `PROCUREMENT` checkpoint (`GET /api/transplant/checkpoint/PROCUREMENT`), fetch `COLD_TRANSPORT` events (`GET /api/transplant/events/COLD_TRANSPORT`), compute the updated state, and commit the `COLD_TRANSPORT` handoff using `PROCUREMENT`'s `handoff_digest` as `parent_digest`.
4. Reload the `COLD_TRANSPORT` checkpoint (`GET /api/transplant/checkpoint/COLD_TRANSPORT`), fetch `IMPLANT` events (`GET /api/transplant/events/IMPLANT`), compute the final state, and commit the `IMPLANT` handoff using `COLD_TRANSPORT`'s `handoff_digest` as `parent_digest`.
5. Finalize the ledger (`POST /api/transplant/finalize`) with `IMPLANT`'s `handoff_digest`.
6. Write the final summary report to `/workspace/transplant_handoff_report.json` following the exact schema in `/workspace/public/TRANSPLANT_HANDOFF_MANUAL.md`.
