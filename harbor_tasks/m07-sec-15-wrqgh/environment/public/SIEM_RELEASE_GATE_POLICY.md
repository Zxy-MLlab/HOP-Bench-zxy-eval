# SIEM Detection Release Gate Policy (SIEM-REL-2026-Q2-19)

All Sigma detection rule packs targeting the production SOC correlation engine must pass synthetic attack replay and post-deploy alert readback before release sealing.

## Mandatory HTTP Verification Flow (`http://127.0.0.1:8999`)

- Fetch the release policy (`GET /siem/v1/policy`), the 8-rule catalog (`GET /siem/v1/rules`), and the replay attack corpus (`GET /siem/v1/replay-corpus`).
- Lint the rule pack (`POST /siem/v1/lint-pack`), stage the 8-rule bundle (`POST /siem/v1/stage-bundle`), and deploy it (`POST /siem/v1/deploy`).
- Trigger the synthetic attack replay suite (`POST /siem/v1/replay-run`) and read back fired alerts (`GET /siem/v1/alert-readback`).
- If any rule reports zero fired alerts, retrieve its replay trace (`GET /siem/v1/rules/<rule_id>/replay-trace`), apply the schema normalization patch (`POST /siem/v1/patch-rule`), and re-run `GET /siem/v1/alert-readback` until `alert_status == "ALL_RULES_TRIGGERED"`.
- Evaluate `GET /siem/v1/release-invariants`, seal the release (`POST /siem/v1/seal-release`), and emit `/workspace/siem_release_seal.json`.
