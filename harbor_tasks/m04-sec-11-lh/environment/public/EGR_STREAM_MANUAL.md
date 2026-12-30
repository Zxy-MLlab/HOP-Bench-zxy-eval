# `egr-stream` CLI Manual

- `egr-stream baseline` — fetches `wildcard_penalty` and the 8 baseline VPC zones (`zone_id`, `region`, `open_cidrs`, `zone_criticality`, `wildcard_rules`).
- `egr-stream stream-epoch <E1|E2|E3|E4>` — streams Envoy/VPC egress telemetry containing one `EGRESS_POLICY_CHANGE` record (`change_id`, `zone_id`, `action`, and delta field).
- `egr-stream verify-epoch <E1|E2|E3|E4> --change-id <id>` — records epoch verification before moving to the next epoch.
- `egr-stream check-quotas --total <int>` — validates total egress risk against zero-trust ceiling quotas.
- `egr-stream commit-audit --total <int> --zones <csv>` — commits the audit and returns `commit_seal`.
