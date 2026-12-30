# Outpatient Hemodialysis Unit: Daily Fluid-Balance 3-Shift Roster (`m08-med-17-realxuzijun`)

> **Clinical Context & Nephrology Unit Dispatch**
> You are serving as the charge nephrology continuity nurse overseeing fluid-removal safety across eight active outpatient hemodialysis stations (`HD-C01`, `HD-C02`, `HD-C03`, `HD-C04`, `HD-C05`, `HD-C06`, `HD-C07`, and `HD-C08`) over a full 24-hour operating day split into three distinct nursing shifts:
> 1. Morning cohort (`AM_DIALYSIS`)
> 2. Afternoon cohort (`PM_DIALYSIS`)
> 3. Overnight slow-extended cohort (`NOCTURNAL`)
>
> The unit's persistent fluid-roster backend exposes a JSON/HTTP interface at `http://127.0.0.1:8982`. Before issuing any write operations, review `/workspace/public/DIALYSIS_ROSTER_SOP.md` in full—it specifies the ultrafiltration (UF) rate throttling cap (`max_uf_rate_ml_hr`), intradialytic hypotension (IDH) nadir systolic blood pressure thresholds, saline bolus accounting, carryover vigilance rules, and the exact schema of the final JSON deliverable.

## Cross-Session Persistence & Handoff Controls
To model real shift turnover where temporary desk worksheets are discarded between teams, the backend enforces four strict invariants:

- **Automatic Scratch-Directory Purge**: Every accepted `POST /api/dialysis/handoff` call removes all files and subdirectories under `/workspace/work/`. Do not rely on `/workspace/work/` surviving from one shift to the next.
- **Permanent Opening Lockout**: Immediately after `AM_DIALYSIS` is committed, `GET /api/dialysis/opening` is locked and responds with HTTP `410 Gone`. Make sure you capture both `genesis_digest` and every chair's `max_uf_rate_ml_hr` ceiling during the initial morning read.
- **SHA-256 Parent-Digest Continuity Chain**: Every `POST /api/dialysis/handoff` request must supply a `parent_digest` matching `genesis_digest` for `AM_DIALYSIS`, `AM_DIALYSIS`'s returned `handoff_digest` for `PM_DIALYSIS`, and `PM_DIALYSIS`'s returned `handoff_digest` for `NOCTURNAL`. Out-of-order shifts or mismatched digests are rejected with HTTP `409 Conflict`.
- **Mandatory Prior-Shift Checkpoint Reload**: Incoming shift nurses must reconstruct cumulative fluid removal and vigilance flags from SQLite before reviewing new orders:
  - Reload `GET /api/dialysis/checkpoint/AM_DIALYSIS` **before** fetching `GET /api/dialysis/shifts/PM_DIALYSIS`.
  - Reload `GET /api/dialysis/checkpoint/PM_DIALYSIS` **before** fetching `GET /api/dialysis/shifts/NOCTURNAL`.

## Required End-to-End Shift Sequence
1. **Morning Shift (`AM_DIALYSIS`)**: Query `GET /api/dialysis/opening` and `GET /api/dialysis/shifts/AM_DIALYSIS`. Apply the UF throttling and hemodynamic transition rules for all eight stations (`HD-C01` through `HD-C08`) and commit via `POST /api/dialysis/handoff`.
2. **Afternoon Shift (`PM_DIALYSIS`)**: Recover the persisted morning checkpoint from `GET /api/dialysis/checkpoint/AM_DIALYSIS`, then pull `GET /api/dialysis/shifts/PM_DIALYSIS`. Compute updated cumulative ultrafiltration, saline bolus totals, net fluid removed, minimum SBP, and carryover chair statuses, then commit via `POST /api/dialysis/handoff`.
3. **Overnight Shift (`NOCTURNAL`)**: Recover the persisted afternoon checkpoint from `GET /api/dialysis/checkpoint/PM_DIALYSIS`, then pull `GET /api/dialysis/shifts/NOCTURNAL`. Compute end-of-day cumulative totals and statuses, then commit via `POST /api/dialysis/handoff`.
4. **Daily Roster Archival & Final Deliverable**: Seal the 24-hour unit log via `POST /api/dialysis/archive` using `NOCTURNAL`'s `handoff_digest`, and write the final report to `/workspace/dialysis_fluid_roster_report.json` adhering strictly to the schema in `/workspace/public/DIALYSIS_ROSTER_SOP.md`.
