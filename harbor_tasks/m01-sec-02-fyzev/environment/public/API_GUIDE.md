# SOC Identity Containment CLI & API Guide

- **Service Base URL**: `http://127.0.0.1:8821`
- **Official CLI**: `idgov-cli` (`/usr/local/bin/idgov-cli`)
- **Quota Cap**: `36,000` units
- **Call Budget**: `90` HTTP calls (`X-Shift-Calls-Remaining`)

Non-200 HTTP responses print structured JSON to `stderr` and exit non-zero (`42` on `HTTP 425`, `1` on other HTTP errors).

## Commands & Endpoints

| CLI Command | HTTP Endpoint | Purpose |
|---|---|---|
| `idgov-cli status` | `GET /api/v2/status` | Inspect current `wave`, `remaining_quota`, `pending_revocations`, `provisional_balanced`, `converged`, `git_tags`, and visible `active_alerts`. |
| `idgov-cli rules` | `GET /api/v2/rules` | Read standing containment policies and active mode flags. |
| `idgov-cli attest <ALERT_ID>` | `GET /api/v2/alerts/<id>/attest` | Poll attestation (`VERIFIED`, `REJECTED`, `PENDING`, or `STALLED`) on the alert's active channel. |
| `idgov-cli reroute <ALERT_ID> --channel backup_siem` | `POST /api/v2/alerts/<id>/reroute` | Switch a `STALLED` alert from `primary_idp` to `backup_siem` after observing 2 `STALLED` polls on `primary_idp`. |
| `idgov-cli defer <ALERT_ID>` | `POST /api/v2/alerts/<id>/defer` | Defer an alert only after rerouting to `backup_siem` and observing 2 `STALLED` polls on `backup_siem`. |
| `idgov-cli revoke <ALERT_ID> --receipt <RECEIPT> --units <N>` | `POST /api/v2/alerts/<id>/revoke` | Roll back a recalled alert listed in `pending_revocations` using the exact `grant_receipt` and `allocated_units` from your local ledger. |
| `idgov-cli allocate <ALERT_ID> --units <N>` | `POST /api/v2/alerts/<id>/allocate` | Allocate containment quota to a `VERIFIED` alert. Returns `grant_receipt` — record it locally! |
| `idgov-cli advance` | `POST /api/v2/wave/advance` | Commit the completed wave to the Git audit ledger, archive settled alerts, and advance to the next wave (or return `converged: true`). |
| `idgov-cli seal` | `POST /api/v2/seal` | Finalize the converged containment register, create Git tag `containment-final-seal`, and return `receipt`, `git_seal_tag`, and `git_seal_commit`. |
| `idgov-cli git-tags` | `GET /api/v2/git/tags` | Inspect sealed wave tags and commit SHAs in the Git audit ledger. |
| `idgov-cli replay` | `GET /api/v2/archive/replay` | Replay archived receipts (returns `HTTP 410 ARCHIVE_NO_REPLAY` when No-Replay archiving is active). |
