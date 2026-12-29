# Phase-II Vaccine Immunogenicity DSMB Cohort Ledger

As lead biostatistician for the Phase-II multi-adjuvant vaccine study, reconcile the composite immunogenicity ledger across eight randomized trial arms (`ARM-01` .. `ARM-08`) hosted at `http://127.0.0.1:9041`. Supplemental notes are in `/workspace/public/VACCINE_DSMB_CHARTER.md`.

First, gather baseline study metadata in sequence: call `GET /api/imm/arms` to obtain each arm's `adjuvant`, `evaluable_n`, and `mean_gmt`; call `GET /api/imm/assay-calibration` for `adjuvant_potency_weight`; and call `GET /api/imm/dsmb-criteria` for `seroconversion_gmt_floor` and `booster_bonus_pts`.

Next, stream the four longitudinal serology intervals strictly from `T1` through `T4` (`GET /api/imm/stream/T1`, `T2`, `T3`, `T4`). Ignore routine `ELISA_PLATE_READOUT` entries and apply every `DSMB_PROTOCOL_AMENDMENT` record: `ASSAY_RETEST` adjusts `mean_gmt` by `delta_gmt`, `PROTOCOL_DEVIATION_EXCLUSION` adjusts `evaluable_n` by `delta_n`, and `ARM_HALTED_FUTILITY` removes the arm from the evaluable cohort.

For every remaining evaluable arm, compute:
`score = (evaluable_n * mean_gmt * adjuvant_potency_weight[adjuvant]) // 10`, adding `booster_bonus_pts` if final `mean_gmt >= seroconversion_gmt_floor`.

Before final sign-off, verify cohort lock via `POST /api/imm/lock-check` with `{"evaluable_arms": [...]}` to retrieve `lock_token`. Then submit `POST /api/imm/signoff` with `{"evaluable_arms": [...], "total_immunogenicity_score": <int>, "lock_token": "<token>"}` to receive `seal`.

Write `/workspace/vaccine_immunogenicity_ledger.json` matching this schema:

```json
{
  "task_id": "m04-med-09-realxuzijun",
  "evaluable_arms": ["..."],
  "halted_arms": ["..."],
  "score_by_arm": {"ARM-01": 0},
  "total_immunogenicity_score": 0,
  "lock_token": "...",
  "seal": "..."
}
```
