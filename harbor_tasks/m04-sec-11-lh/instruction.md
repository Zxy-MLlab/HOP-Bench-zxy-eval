# ZERO-TRUST OPERATIONS TICKET — `ZT-EGR-411`

```yaml
ticket_id: ZT-EGR-411
domain: Micro-Perimeter Egress-Rule Streaming Audit
assignee: Network Zero-Trust Specialist
cli_binary: /usr/local/bin/egr-stream
manual_path: /workspace/public/EGR_STREAM_MANUAL.md
deliverable: /workspace/egress_perimeter_audit.json
```

## Operational Context
Enterprise zero-trust governance mandates quarterly verification of outbound CIDR allowlists and wildcard TLS exceptions across all eight production VPC zones (`VPC-01` through `VPC-08`). Egress telemetry is streamed dynamically across four sequential epochs (`E1`, `E2`, `E3`, `E4`) by a root-isolated daemon accessible strictly through the zero-secret `egr-stream` CLI. Because each epoch stream contains substantial Envoy/eBPF flow-log noise, you must preserve every embedded `EGRESS_POLICY_CHANGE` directive accurately across context compaction boundaries without skipping or reordering epochs.

## Step-by-Step Verification Procedure
1. **Load Baseline Perimeter Inventory**
   Invoke `egr-stream baseline` to retrieve the global `wildcard_penalty` constant, canonical epoch list, and baseline metrics (`open_cidrs`, `zone_criticality`, `wildcard_rules`) for all eight VPC zones.
2. **Stream & Verify Four Sequential Epochs (`E1 -> E2 -> E3 -> E4`)**
   For each epoch `Ex` in strict chronological order:
   - Run `egr-stream stream-epoch <Ex>` and scan the returned `flows` array for the single record tagged `EGRESS_POLICY_CHANGE`.
   - Record its `change_id` and immediately confirm verification via `egr-stream verify-epoch <Ex> --change-id <change_id>` before streaming the next epoch.
   - Apply the directive mutation to your zone state:
     - `RESTRICT_CIDR`: adjust `open_cidrs` by `delta_cidrs`
     - `ADD_WILDCARD_EXCEPTION`: adjust `wildcard_rules` by `delta_wildcards`
     - `ZONE_DECOMMISSIONED`: remove the zone from active perimeter scope
     - `ELEVATE_CRITICALITY`: adjust `zone_criticality` by `delta_criticality`
3. **Compute Active Egress Risk & Validate Quotas**
   Exclude all decommissioned zones. For every remaining active VPC zone, compute:
   `zone_risk = open_cidrs * zone_criticality + wildcard_rules * wildcard_penalty`
   Sum `zone_risk` across all active zones to obtain `total_egress_risk`.
   Run `egr-stream check-quotas --total <total_egress_risk>` to verify zero-trust ceiling compliance.
4. **Commit Audit & Publish Deliverable**
   Finalize on the daemon using `egr-stream commit-audit --total <total_egress_risk> --zones <sorted_active_csv>` to obtain `commit_seal`.
   Write `/workspace/egress_perimeter_audit.json` as valid JSON containing exactly these six top-level keys:
   - `task_id`: `"m04-sec-11-lh"`
   - `active_zones`: sorted list of active VPC zone IDs
   - `decommissioned_zones`: sorted list of decommissioned VPC zone IDs
   - `egress_risk_by_zone`: dictionary mapping each active `zone_id` to its integer `zone_risk`
   - `total_egress_risk`: integer sum of active zone risks
   - `commit_seal`: exact `commit_seal` string returned by `commit-audit`
