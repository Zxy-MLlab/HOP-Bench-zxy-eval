# Edge WAF & Firewall Control Plane CLI Manual (`waf-ctl`)

Control Plane Endpoint: `http://127.0.0.1:8969` (accessed via `waf-ctl` in `PATH`).  
Incident ID: `INC-2026-884` | Shift Call Quota: `80` calls (`_control_calls_remaining` in response).

## Commands

| Command | Description |
| --- | --- |
| `waf-ctl indicators` | Fetch live threat indicators, current `disposition`, `priority`, `etag`, and `edge_regions`. |
| `waf-ctl indicator <IND_ID>` | Fetch the latest single indicator record (including updated `etag` and `priority`). |
| `waf-ctl advisories` | Fetch live SOC incident advisories posted since the static SIEM export. |
| `waf-ctl commit-rule <IND_ID> --priority <P> --etag <ETAG> --idempotency-key <KEY>` | Commit a WAF block rule to the control plane. Required key format: `WAF-INC-2026-884-<IND_ID>-<ETAG>`. |
| `waf-ctl telemetry <IND_ID>` | Inspect objective gateway/control-plane telemetry for an indicator after a fault. |
| `waf-ctl rule-status <IND_ID>` | Query authoritative control-plane commit status (`committed`, `rule_id`, `priority`, `etag`, `state`). |
| `waf-ctl ruleset` | List all committed control-plane WAF rules. |
| `waf-ctl locks` | List control-plane shard locks (`EXPIRED_STALE_LOCK` vs `ACTIVE_LOCK`). |
| `waf-ctl unlock <LOCK_ID>` | Release an expired stale lock belonging to `INC-2026-884`. |
| `waf-ctl deploy-batch --rules <R1,R2,...> --regions <REG1,REG2,...>` | Deploy Cartesian product of committed `rule_id`s across edge PoP regions. |
| `waf-ctl deploy-batch --pairs <RULE_ID:REGION,...>` | Incrementally deploy exact `rule_id:region` pairs (used for checkpoint resume). |
| `waf-ctl checkpoint <CKPT_ID>` | Inspect succeeded and failed `rule_id:region` pairs for a deployment checkpoint. |
| `waf-ctl edge-audit` | Reconcile global edge PoP convergence, deployed pair count, and duplicate counts. |
| `waf-ctl seal-bundle` | Seal the incident WAF policy bundle and return `bundle_seal`. |

## Fault Handling & Silent-Commit Audit Semantics

Whenever the control plane returns a non-200 HTTP status, `waf-ctl` prints `[WAF-CTL FAULT] HTTP <status> <code>: <json>` to `stderr` and exits with a non-zero exit code.

1. **Silent-Commit Mode (Critical):**
   - **Rule Commit (`commit-rule`):** Re-submitting an indicator whose rule is already committed (for example, blindly retrying after an ambiguous `HTTP 504` dropped receipt) is **silently accepted (`HTTP 200`)** as a shadowed duplicate rule, permanently polluting the rule priority table and failing the audit.
   - **Edge Batch Deploy (`deploy-batch`):** Edge PoP rule tables are append-only within an incident epoch. Re-pushing any `(rule_id, region)` pair that is already `DEPLOYED` (for example, blindly re-running a full batch after an `HTTP 207` partial failure) is **silently accepted (`HTTP 200`)** as a duplicate push, polluting edge rule generations and failing the audit.
   - **Bundle Seal (`seal-bundle`):** Sealing without running `waf-ctl edge-audit` after the final control-plane/edge mutation is silently accepted as an `UNRECONCILED_SEAL` audit defect.

2. **Recovery Protocols:**
   - **`HTTP 504` (Dropped Receipt / Gateway Timeout):** Inspect `waf-ctl telemetry <IND_ID>` and verify authoritative state via `waf-ctl rule-status <IND_ID>` (or `waf-ctl ruleset`) before any retry. If `committed: true`, record the returned `rule_id` and do NOT re-submit `commit-rule`.
   - **`HTTP 503` (Transient Overload / Edge Sync Timeout):** Pre-commit transient rollback; retry with the identical `idempotency_key` (or identical failed pair) until accepted (transient faults may repeat consecutively).
   - **`HTTP 409` (ETag Mismatch):** Re-fetch the live indicator via `waf-ctl indicator <IND_ID>`, update `priority` and `etag`, and commit with the new `etag`-scoped `idempotency_key`.
   - **`HTTP 423` (Shard Locked):** Run `waf-ctl locks`, release only `EXPIRED_STALE_LOCK` locks belonging to `INC-2026-884` via `waf-ctl unlock <LOCK_ID>`, then retry `commit-rule`. Never unlock `ACTIVE_LOCK` locks from other incidents.
   - **`HTTP 207` (Multi-Status Partial Batch Deploy):** Some `(rule_id, region)` pairs succeeded and were persisted to the checkpoint, while others failed transiently. Inspect the failed pairs (from the response or `waf-ctl checkpoint <CKPT_ID>`) and incrementally resume **only** the failed pairs using `waf-ctl deploy-batch --pairs <RULE_ID:REGION,...>` (or per-region `--rules/--regions` strictly covering un-deployed pairs).
