# `iam-stream` CLI Reference

- `iam-stream describe-policy` — prints hygiene weighting constants (`mfa_exemption_weight`, `cycles`).
- `iam-stream list-ous` — lists the 8 AWS/GCP org units (`ou_id`, `cloud`, `name`, `stale_keys`, `priv_factor`, `mfa_exempt`).
- `iam-stream fetch-cycle <C1|C2|C3|C4>` — streams dormant-key scanner telemetry containing one `IAM_HYGIENE_MANDATE` record (`mandate_id`, `ou_id`, `action`, and delta field).
- `iam-stream ack-cycle <C1|C2|C3|C4> --mandate-id <id>` — acknowledges the extracted mandate for that cycle before moving to the next cycle.
- `iam-stream seal-hygiene --total <int> --active <OU-01,OU-02,...>` — seals final hygiene debt and returns `archive_seal`.
