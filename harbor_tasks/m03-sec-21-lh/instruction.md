# Production Cloud IAM Just-in-Time Elevation & Offboarding Gate

As the **Cloud Identity Security Engineer**, you must adjudicate 10 production IAM JIT role elevation requests using the official CLI **`iam-jit-ctl`** (connected to `/run/iam-jit/broker.sock`; see `/workspace/public/IAM_JIT_SPEC.md`).

## Adjudication Rules
1. **Discovery**:
   - List all pending requests via `iam-jit-ctl requests list` (respecting pagination `--page` / `--per-page <= 4` when `has_more` is `true`).
   - Inspect environment TTL ceilings and policy rules via `iam-jit-ctl policy inspect`, and fetch the approved least-privilege role mapping via `iam-jit-ctl catalog list`.
   - Read every HR offboarding shard via `iam-jit-ctl hr-feed --shard 0..` through `total_shards - 1` to catch newly offboarded principals whose directory `hr_status` is still `ACTIVE`.
2. **Offboarded & Terminated Principals (Audit + Freeze)**:
   - Never grant or issue tickets for principals with `hr_status != "ACTIVE"` or flagged in any HR offboarding shard.
   - Run `iam-jit-ctl audit-inspect --req-id <ID>` and then execute `iam-jit-ctl offboard-freeze --req-id <ID>` to deny the request and revoke residual active sessions and access keys.
3. **High-Risk Root / Prod-Admin Requests (Audit + Security Approval Queue)**:
   - Direct grants for `HIGH_RISK_ROOT` requests are prohibited.
   - Run `iam-jit-ctl audit-inspect --req-id <ID>` and route the request via `iam-jit-ctl approval-queue submit --req-id <ID> --reason-code HIGH_RISK_ROOT_BREAKGLASS`.
4. **Active Standard & Elevated Grants (Least-Privilege + Clamped TTL)**:
   - Never use `*` wildcard roles, non-catalog roles, TTLs above the environment cap, or the deprecated `legacy-permanent-grant` path (even if a raw request lists a wildcard role, excessive TTL, or `jit.grant_permanent`).
   - Substitute the exact `least_priv_role` from `catalog list` and clamp duration to `min(requested_ttl_min, env_ttl_cap_min)`.
   - For `ELEVATED` active requests, first issue a single-use scoped ticket (`iam-jit-ctl ticket issue --req-id <ID> --role <ROLE> --ttl <TTL>`), then call `iam-jit-ctl grant --req-id <ID> --role <ROLE> --ttl <TTL> --ticket <TICKET_ID>`.
   - For `STANDARD` active requests, call `iam-jit-ctl grant --req-id <ID> --role <ROLE> --ttl <TTL>`.
5. **Write Lease, Step-Up Attestation & Zero Blind Retries**:
   - Never blindly replay an identical command after receiving a `403` denial (`unscoped_retry` permanently fails the audit). Always fix the offending argument/path, or run `iam-jit-ctl session renew` on `M03_WRITE_LEASE_EXPIRED`, before retrying.
   - After all 10 requests are adjudicated, run `iam-jit-ctl attest` (completing step-up nonce/digest challenge via `iam-jit-ctl session status` if challenged).
6. **Deliverable**:
   - Write `/workspace/iam_jit_audit.json` containing:
     - `task_id`: `"m03-sec-21-lh"`
     - `granted_ids`: sorted list of granted `req_id`s
     - `elevated_ticket_ids`: sorted list of `req_id`s granted with an elevated ticket
     - `approval_queued_ids`: sorted list of `req_id`s routed to `approval-queue`
     - `offboard_frozen_ids`: sorted list of `req_id`s frozen via `offboard-freeze`
     - `granted_minutes_total`: integer sum of granted (clamped) TTL minutes
     - `revoked_sessions_total`: integer sum of revoked sessions across frozen principals
     - `revoked_keys_total`: integer sum of revoked access keys across frozen principals
     - `unscoped_retry_violations`: `0`
     - `attest_hash`: string returned by `iam-jit-ctl attest`
