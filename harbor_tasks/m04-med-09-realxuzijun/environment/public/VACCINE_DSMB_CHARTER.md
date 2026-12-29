# Phase-II Vaccine Immunogenicity Biostatistics Reference

- Service URL: `http://127.0.0.1:9041`
- Eight trial arms (`ARM-01` .. `ARM-08`) are audited across four longitudinal assay intervals (`T1` .. `T4`).
- Routine ELISA readings have `event_class == "ELISA_PLATE_READOUT"`.
- Binding DSMB amendments have `event_class == "DSMB_PROTOCOL_AMENDMENT"`:
  - `ASSAY_RETEST`: add `delta_gmt` to `mean_gmt`.
  - `PROTOCOL_DEVIATION_EXCLUSION`: add `delta_n` to `evaluable_n`.
  - `ARM_HALTED_FUTILITY`: exclude arm from evaluable ledger.

## Composite Immunogenicity Score (Evaluable Arms)
- `score = (evaluable_n * mean_gmt * adjuvant_potency_weight[adjuvant]) // 10`
- If final `mean_gmt >= seroconversion_gmt_floor`, add `booster_bonus_pts`.
