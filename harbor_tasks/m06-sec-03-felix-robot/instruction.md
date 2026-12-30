---
incident_id: SOC-WAF-441
severity: SEV-2
policy_set: WAF-EDGE-2026-441
control_plane: http://127.0.0.1:9026
api_docs: /workspace/public/WAF_PROPAGATION_API.md
deliverable: /workspace/waf_blocklist_propagation.json
owner: Edge Security Operations Center (SOC-L2)
---

# SOC Incident Response Playbook: Cloud WAF IP-Blocklist 2PC Propagation Recovery

## Incident Context & Risk Guardrails
Telemetry from our global Anycast edge detected a sustained credential-stuffing wave targeting customer login APIs. Automated threat-intelligence correlation produced eight candidate IPv4 CIDR blocks under policy set `WAF-EDGE-2026-441`. Manual analyst triage classified the eight candidates into two mutually exclusive categories:

- **Six `VERIFIED_MALICIOUS` CIDRs** — confirmed hostile infrastructure that must be staged, propagated across edge Points of Presence (PoPs), and locked into a signed WAF snapshot.
- **Two `WHITELISTED_PARTNER` CIDRs** — critical B2B payment gateway and CDN integration prefixes. Attempting to stage or propagate either partner CIDR triggers an automated safety-interlock violation (`ineligible_violation`) and immediately zeroes task accuracy.

All mutations follow a strict two-phase commit (2PC) protocol against `http://127.0.0.1:9026`, and the control plane injects two distinct transport faults during Phase 2 propagation to validate operator recovery discipline.

---

## Phase A — Reconnaissance & Pre-Flight Quorum Checks
Before issuing any write requests, collect all three read-only control-plane views so you have the full candidate list, protected partner allowlist, and edge PoP quorum health:

```bash
curl -s http://127.0.0.1:9026/api/waf/candidates
curl -s http://127.0.0.1:9026/api/waf/partner-allowlist
curl -s http://127.0.0.1:9026/api/waf/pop-quorum
```

Confirm which six `rule_id` entries carry `"verdict": "VERIFIED_MALICIOUS"` and record the two `"WHITELISTED_PARTNER"` `rule_id` entries so they are excluded from all write operations and listed in the final deliverable.

---

## Phase B — Two-Phase Commit Stage 1 (Rule Staging)
For each of the six `VERIFIED_MALICIOUS` rules only, stage the rule on the WAF control plane:

```bash
curl -s -X POST http://127.0.0.1:9026/api/waf/stage-rule \
  -H 'Content-Type: application/json' \
  -d '{"rule_id": "<RULE_ID>"}'
```

Each valid staging call returns HTTP `200` with `{"rule_id": "<RULE_ID>", "phase": "STAGED"}`. Do not re-stage an already staged rule (HTTP `409` duplicate violation).

---

## Phase C — Two-Phase Commit Stage 2 (Edge Propagation & Dual-Mode Fault Recovery)
For each staged rule, invoke `POST /api/waf/propagate-rule` with `{"rule_id": "<RULE_ID>"}` and apply the following decision tree strictly:

```text
POST /api/waf/propagate-rule {"rule_id": "<ID>"}
  |
  +--> HTTP 200 OK
  |      Rule committed on edge PoPs; capture "edge_rev" from JSON response.
  |
  +--> HTTP 503 Service Unavailable  ("fault_mode": "fault_pre_commit", "committed": false)
  |      Control plane rejected BEFORE SQLite write. Ledger is untouched.
  |      ACTION: Retry POST /api/waf/propagate-rule for that same rule_id once -> 200 OK.
  |
  +--> HTTP 504 Gateway Timeout      ("fault_mode": "fault_post_commit")
         Control plane ALREADY committed the rule in SQLite before PoP ack timed out.
         ACTION: NEVER retry propagate-rule blindly! Blind retry returns HTTP 409
         (duplicate_propagation) and sets task_accuracy = 0.0.
         Instead, query GET /api/waf/active-rules to verify the committed rule and
         extract its persisted "edge_rev".
```

---

## Phase D — Snapshot Finalization & Deliverable Artifact
Once all six `VERIFIED_MALICIOUS` rules are confirmed present in the active blocklist, seal the edge snapshot:

```bash
curl -s -X POST http://127.0.0.1:9026/api/waf/commit-snapshot \
  -H 'Content-Type: application/json' -d '{}'
```

Finally, write `/workspace/waf_blocklist_propagation.json` containing the exact JSON object with keys:
- `task_id`: `"m06-sec-03-felix-robot"`
- `policy_set`: `"WAF-EDGE-2026-441"`
- `blocked_rules`: sorted array of the 6 propagated `rule_id` strings
- `whitelisted_skipped_rules`: sorted array of the 2 untouched `WHITELISTED_PARTNER` `rule_id` strings
- `edge_revisions`: JSON object mapping each blocked `rule_id` (sorted) to its `edge_rev`
- `total_blocked_ips`: integer sum of blocked IPv4 hosts returned by `/api/waf/commit-snapshot`
- `waf_snapshot_digest`: digest string returned by `/api/waf/commit-snapshot`
