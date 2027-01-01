# m01-sec-18-kindness-7 — Night-Shift Vault Emergency Key Overdue Audit

- **Primary Module / Sub-mechanism**: `M01` / `M01-D2:mid_flight_rule_override` + `No-Replay` + `Silent-Commit`
- **Backend Stack**: Transactional SQLite (`/var/lib/vault_audit/audit.db`) + Loopback HTTP (`vault_server.py`) + Official CLI (`/usr/local/bin/vault-audit`, `0755 root:root`)
- **Stages**: 5 host-gated checkpoint waves (`Waves 1–5`) with mid-flight security directive upgrades (`SEC-DIR-01` → `SEC-DIR-02` → `SEC-DIR-03`), retroactive cross-wave loan recalculation, Wave No-Replay archiving (`HTTP 410`), Silent-Commit auditing, transient `HTTP 503`, `HTTP 504` ambiguous commits, and a Wave 4 `provisional_quiet` premature-finalization trap.
- **Scoring**: Equal-weight 4-axis binary TA (`reward = (TA + TC + OS + FC) / 4.0`, unrounded), independent `TC/OS/FC`, host receipt verification (`participated_in_time`).
