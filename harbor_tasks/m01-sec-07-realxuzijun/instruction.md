# Multi-Cluster Secret-Lease Revocation Runbook

Controller: `http://127.0.0.1:9013` | Docs: `/workspace/public/LEASE_REVOCATION_RUNBOOK.md` | Budget: **40** calls (excluding `/health`).

## Mission
Rotate Vault PKI root across **8 Kubernetes clusters** sharing **200** global revocation quota units. Stale sidecars re-mint leases across **3 gated rounds**; Round `N+1` stays locked until Round `N` finishes and advances.

## Procedure
1. Read `GET /api/lease/policy` and `GET /api/lease/clusters`.
2. Repeat for each unlocked round until `POST /api/lease/advance` returns `"converged": true`:
   - Poll `GET /api/lease/renewals`.
   - Quarantine **all** active-round renewals first (`POST /api/lease/quarantine-sidecar`).
   - Rebalance quota for each (`POST /api/lease/rebalance-quota`) from the cluster with maximum surplus (`revocation_quota - stale_leases`, tie-break lexicographical `cluster_id`).
   - Advance via `POST /api/lease/advance`.
3. Confirm `ready_to_seal: true` via `GET /api/lease/convergence-status`, then call `POST /api/lease/seal`.
4. Save the `/api/lease/seal` JSON response to `/workspace/lease_revocation_report.json`.
