# Lease Revocation Controller API Reference (`http://127.0.0.1:9013`)

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness probe (not counted toward call budget). |
| `GET` | `/api/lease/policy` | Returns `plan_id`, `call_budget` (40), `total_quota` (200), `donor_rule`, and current round metadata. |
| `GET` | `/api/lease/clusters` | Lists all 8 Kubernetes clusters with `revocation_quota`, `stale_leases`, and computed `surplus`. |
| `GET` | `/api/lease/renewals` | Lists stale-sidecar lease renewal events unlocked for the **current** round. |
| `POST` | `/api/lease/quarantine-sidecar` | Body: `{"renewal_id": "REN-R1-01"}`. Quarantines the sidecar and books its renewed lease count onto the target cluster. |
| `POST` | `/api/lease/rebalance-quota` | Body: `{"renewal_id": "REN-R1-01", "donor_cluster": "K8S-USW1-STAGE", "quota_units": 6}`. Transfers quota from the highest-surplus donor cluster (lexicographical tie-break) to the target cluster. |
| `POST` | `/api/lease/advance` | Body: `{}`. Validates the current round is resolved, unlocks the next round's renewals, or marks `converged: true` after Round 3. |
| `GET` | `/api/lease/convergence-status` | Returns `converged`, `ready_to_seal`, and overload counts. |
| `POST` | `/api/lease/seal` | Body: `{}`. Seals the converged revocation plan and returns `revocation_digest` and the canonical report fields. |

## Notes
- Every call (except `/health`) increments `calls_used`. Exceeding 40 calls yields HTTP `429`.
- You cannot advance a round while any renewal in that round is not `RESOLVED` or while any cluster has `stale_leases > revocation_quota`.
- You cannot call `/api/lease/seal` before `converged` is `true`.
