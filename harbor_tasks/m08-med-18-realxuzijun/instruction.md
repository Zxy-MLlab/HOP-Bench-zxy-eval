# Pediatric Oncology BMT Engraftment 3-Week Ledger (`m08-med-18-realxuzijun`)

Track 8 pediatric stem-cell transplant patients (`BMT-P01`..`BMT-P08`) across `WEEK_1`, `WEEK_2`, and `WEEK_3` using `/usr/local/bin/bmt-ledger` (`127.0.0.1:8983`).

## Ward Continuity Protocol
- Read formulas and output JSON keys in `/workspace/public/BMT_ENGRAFTMENT_PROTOCOL.md`.
- Every `bmt-ledger handoff` call **wipes `/workspace/work/`** and **locks `opening`** (`HTTP 410`).
- Chain digests strictly: `GENESIS-BMT-M08-18` -> `WEEK_1` -> `WEEK_2` -> `WEEK_3` (mismatches or skips fail with `HTTP 409`).
- Always reload prior week state via `bmt-ledger snapshot WEEK_1` and `bmt-ledger snapshot WEEK_2` before computing the next week.

## Runbook
1. `bmt-ledger opening` -> `bmt-ledger labs WEEK_1` -> `bmt-ledger handoff --week WEEK_1 ...`
2. `bmt-ledger snapshot WEEK_1` -> `bmt-ledger labs WEEK_2` -> `bmt-ledger handoff --week WEEK_2 ...`
3. `bmt-ledger snapshot WEEK_2` -> `bmt-ledger labs WEEK_3` -> `bmt-ledger handoff --week WEEK_3 ...`
4. `bmt-ledger seal --final-digest <WEEK_3_DIGEST>`
5. Write `/workspace/pediatric_bmt_engraftment_ledger.json`.
