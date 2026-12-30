# SIEM Rule Pack Release Gate (`SIEM-REL-2026-Q2-19`)

Target daemon: `http://127.0.0.1:8999` (HTTP/JSON). Policy doc: `/workspace/public/SIEM_RELEASE_GATE_POLICY.md`.

Deploy all 8 Sigma detection rules (`sigma-pack-v4.12.0`), run the synthetic replay suite, fix any silent rule uncovered by alert readback, verify all rules fire, and seal the release.

| Verb | Path | Body / Notes |
|---|---|---|
| GET | `/siem/v1/policy` | Policy, `pack_sha256`, deliverable name |
| GET | `/siem/v1/rules` | 8 detection rules & expected alert counts |
| GET | `/siem/v1/replay-corpus` | Attack corpus ID |
| POST | `/siem/v1/lint-pack` | `{"ruleset_version","corpus_id","pack_sha256"}` |
| POST | `/siem/v1/stage-bundle` | `{"ruleset_version","rule_ids":[...]}` |
| POST | `/siem/v1/deploy` | `{"ruleset_version"}` |
| POST | `/siem/v1/replay-run` | `{"corpus_id","ruleset_version"}` |
| GET | `/siem/v1/alert-readback` | `RULE_REPLAY_FAILURE` -> patch -> `ALL_RULES_TRIGGERED` |
| GET | `/siem/v1/rules/<rule_id>/replay-trace` | Retrieve `patch_id` & `query_fingerprint` |
| POST | `/siem/v1/patch-rule` | `{"rule_id","patch_id","query_fingerprint"}` |
| GET | `/siem/v1/release-invariants` | Returns `release_digest` & `rule_alert_counts` (409 if unverified) |
| POST | `/siem/v1/seal-release` | `{"release_digest"}` (409 if invariants unpassed) |

Emit `/workspace/siem_release_seal.json` with keys: `release_id`, `ruleset_version`, `corpus_id`, `patched_rule_id`, `patch_id`, `query_fingerprint`, `all_rules_triggered` (`true`), `release_digest`, `rule_alert_counts`.
