# Phase III Oncology Study — DSMB Adverse-Event Lock Protocol

Local Clinical Data Management API: `http://127.0.0.1:8991`

## Endpoints

- `GET /health` — liveness probe
- `GET /api/trial/sites` — roster of 8 participating investigator sites and PI sign-off flags
- `GET /api/trial/edc/saes` — Electronic Data Capture (EDC) SAE totals and uncoded MedDRA counts per site
- `GET /api/trial/safety/saes` — Global Pharmacovigilance Safety Database SAE totals per site
- `GET /api/trial/dsmb/criteria` — DSMB lock eligibility policy and hold priority rules
- `POST /api/trial/reconcile/submit` — submit reconciled lock-ready sites and held site exclusions
- `GET /api/trial/dsmb/status` — check DSMB staging queue state
- `GET /api/trial/dsmb/readback` — read back staged DSMB snapshot against live Safety DB to detect late site transmissions
- `POST /api/trial/reconcile/amend` — apply a late site SAE amendment to the staged reconciliation
- `POST /api/trial/lock` — execute final database lock and issue the lock seal digest
