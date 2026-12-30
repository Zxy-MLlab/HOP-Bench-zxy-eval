# NETSEC CAB DIRECTIVE `CAB-FW-2026` — MULTI-REGION FIREWALL SHADOW-AUDIT LEDGER

| Field | Specification |
|---|---|
| Task Identifier | `m04-sec-20-fyzev` |
| Audit Domain | Multi-Region Firewall Rule-Hit Shadow-Audit Streaming Ledger |
| Managed Fleet | `FW-01` through `FW-08` (8 regional perimeter, hub, and transit firewalls) |
| Stream Epochs | `E1`, `E2`, `E3`, `E4` (strict chronological ingestion required) |
| Zero-Secret CLI | `/usr/local/bin/fw-stream` (reference: `/workspace/public/FW_STREAM_REF.md`) |
| Final Deliverable | `/workspace/firewall_shadow_ledger.json` |

## Operational Background & Isolation Notice
Global network security governance requires quarterly verification of shadowed ACL rules and permissive `ANY/ANY` fallback matches across all eight regional firewall appliances. Each epoch stream carries substantial stateful L4/L7 hit-log noise generated dynamically by the root-isolated audit daemon (`/opt/fw_stream`, `/var/lib/fw_stream`, `/var/log/hop`). You must preserve every embedded `FIREWALL_RULE_AMENDMENT` directive accurately across context boundaries without skipping epochs or issuing invalid CLI queries.

## Glossary of Tracked Firewall Metrics
- `shadow_rules`: count of shadowed/redundant ACL entries currently active on the firewall appliance.
- `zone_weight`: blast-radius multiplier assigned to the firewall's regional trust zone.
- `any_any_hits`: count of permissive `ANY/ANY` fallback rule matches observed during shadow evaluation.
- `any_any_penalty`: global surcharge constant retrieved from `fw-stream scoring`.

## Mandatory Execution Procedure
1. **Load Baseline Inventory & Scoring Constants**
   - Run `fw-stream firewalls` to fetch baseline metrics for `FW-01` through `FW-08`.
   - Run `fw-stream scoring` to retrieve `any_any_penalty` and the canonical `epochs` list.
2. **Stream & Verify Four Sequential Epochs (`E1` -> `E2` -> `E3` -> `E4`)**
   For each epoch `Ex` in exact order:
   - Execute `fw-stream stream-epoch <Ex>` and scan the returned `hits` array for the single record tagged `FIREWALL_RULE_AMENDMENT`.
   - Immediately confirm verification via `fw-stream verify-epoch <Ex> --amendment-id <amendment_id>` before streaming the next epoch.
   - Apply the state mutation to the target `firewall_id`:
     * `PRUNE_SHADOW_RULES`: adjust `shadow_rules` by `delta_shadow`
     * `FLAG_ANY_ANY_HIT`: adjust `any_any_hits` by `delta_any_any`
     * `PROMOTE_ZONE_WEIGHT`: adjust `zone_weight` by `delta_weight`
     * `DECOMMISSION_FIREWALL`: move the firewall into `decommissioned_firewalls` and omit it from active risk calculations
3. **Compute Active Shadow Risk & Execute Closing Gates**
   For every active firewall, compute:
   `shadow_risk = shadow_rules * zone_weight + any_any_hits * any_any_penalty`
   Sum across all active firewalls to obtain `total_shadow_risk`, then run:
   - `fw-stream evaluate --total <total_shadow_risk>`
   - `fw-stream policy-gate --active <sorted_active_csv> --decommissioned <sorted_decommissioned_csv>`
   - `fw-stream seal --total <total_shadow_risk>` (capture `ledger_seal`)

## Acceptance Criteria for `/workspace/firewall_shadow_ledger.json`
Write valid JSON containing exactly six top-level keys: `task_id` (`"m04-sec-20-fyzev"`), `active_firewalls` (lexicographically sorted), `decommissioned_firewalls` (lexicographically sorted), `shadow_risk_by_firewall` (dict mapping each active `firewall_id` to integer `shadow_risk`), `total_shadow_risk` (integer), and `ledger_seal` (exact string returned by `seal`).
