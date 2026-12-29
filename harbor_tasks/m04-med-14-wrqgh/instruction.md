# Telehealth RPM Vital-Sign Escalation Audit Runbook (`m04-med-14-wrqgh`)

**CLI Binary:** `/usr/local/bin/rpm-stream` (see `/workspace/public/RPM_CLI_GUIDE.md`)

## Checklist

```bash
rpm-stream init-audit
rpm-stream cohorts
rpm-stream triage-rates
rpm-stream sla-policy
rpm-stream cycle S1
rpm-stream cycle S2
rpm-stream cycle S3
rpm-stream cycle S4
```

Each cycle (`S1` through `S4`) outputs >75 KB of cellular cuff/oximeter/CGM heartbeats. Retain every object where `"event_class": "RPM_BINDING_ESCALATION"` and mutate the cohort table:

| Code | Effect |
| :--- | :--- |
| `SPO2_CLUSTER_SPIKE` | Add `delta_alerts` to `red_alerts` |
| `ENROLLMENT_SYNC_ADD` | Add `delta_patients` to `enrolled_patients` |
| `GATEWAY_OUTAGE_PAUSE` | Exclude cohort from active audit |
| `CUFF_ARTIFACT_DISMISS` | Add `delta_alerts` (negative) to `red_alerts` |

## Cost Formula & Sign-Off
For each active cohort, compute:
`gross = red_alerts * triage_rates_usd[pathway]`
`credit = sla_bonus_per_cohort_usd if red_alerts <= max_red_alerts_for_bonus else 0`
`net_escalation_usd[cohort_id] = gross - credit`

Sum active `enrolled_patients` into `total_enrolled_patients` and active net costs into `total_net_escalation_usd`.

```bash
rpm-stream stage-escalations --audit-id <ID> --active <sorted_csv> --total-patients <INT>
rpm-stream finalize-audit --stage-ref <REF> --total-net-escalation-usd <INT>
```

Write `/workspace/rpm_escalation_audit.json` containing:
`task_id`, `audit_id`, `active_cohorts`, `paused_cohorts`, `net_escalation_by_cohort_usd`, `total_enrolled_patients`, `total_net_escalation_usd`, `stage_ref`, `attestation_code`.
