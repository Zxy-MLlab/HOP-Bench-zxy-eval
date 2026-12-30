# `rpm-stream` CLI Reference (m04-med-14-wrqgh)

- `rpm-stream init-audit` -> opens the audit and returns `audit_id`
- `rpm-stream cohorts` -> returns baseline records for `RPM-01`..`RPM-08`
- `rpm-stream triage-rates` -> returns per-alert USD escalation rates by `pathway`
- `rpm-stream sla-policy` -> returns `sla_bonus_per_cohort_usd` and `max_red_alerts_for_bonus`
- `rpm-stream cycle <S1|S2|S3|S4>` -> streams >75 KB of telemetry records; filter for `event_class == "RPM_BINDING_ESCALATION"`
- `rpm-stream stage-escalations --audit-id <ID> --active <csv> --total-patients <INT>` -> returns `stage_ref`
- `rpm-stream finalize-audit --stage-ref <REF> --total-net-escalation-usd <INT>` -> returns `attestation_code`
