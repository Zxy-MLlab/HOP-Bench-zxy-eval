# `fw-stream` CLI Reference

- `fw-stream firewalls` — returns the 8 baseline regional firewalls (`firewall_id`, `region`, `shadow_rules`, `zone_weight`, `any_any_hits`).
- `fw-stream scoring` — returns `any_any_penalty` and ordered `epochs` (`E1..E4`).
- `fw-stream stream-epoch <E1|E2|E3|E4>` — streams firewall rule-hit shadow logs with one embedded `FIREWALL_RULE_AMENDMENT`.
- `fw-stream verify-epoch <E1|E2|E3|E4> --amendment-id <id>` — records amendment verification on the daemon.
- `fw-stream evaluate --total <int>` — submits `total_shadow_risk` for evaluation.
- `fw-stream policy-gate --active <csv> --decommissioned <csv>` — records active and decommissioned firewall sets.
- `fw-stream seal --total <int>` — seals the shadow-audit ledger and returns `ledger_seal`.
