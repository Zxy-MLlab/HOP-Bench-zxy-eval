# Change Advisory CHG-MESH-2026-4418 — Zero-Trust mTLS Mesh Policy Cutover

**Role:** Mesh Security Engineer  
**Control Plane:** `http://127.0.0.1:8998` via `/usr/local/bin/mesh-pub`  
**Runbook:** `/workspace/public/MTLS_MESH_PUBLISH_RUNBOOK.md`

Execute the production mTLS cutover across all eight service-mesh namespaces without skipping drift readback or handshake verification.

```text
Stage A (Discovery & Trust):
  mesh-pub charter
  mesh-pub namespaces
  mesh-pub policy-bundle
  mesh-pub validate-trust --revision <rev> --trust-domain <domain> --sha256 <hash>

Stage B (Plan & Bulk Apply):
  mesh-pub compile-plan --payload '{"policy_revision":"...","namespace_ids":[...]}'
  mesh-pub apply --revision <rev>

Stage C (Post-Publish Drift Readback & Sidecar Resync):
  mesh-pub drift-readback
  # On DRIFT_DETECTED, inspect and resync the drifted namespace:
  mesh-pub sidecar-diag --ns <namespace_id>
  mesh-pub resync --ns <namespace_id> --revision <rev> --token <resync_token>
  mesh-pub drift-readback   # Must return ZERO_DRIFT

Stage D (Handshakes, Signoff Gate & Seal):
  mesh-pub handshake-check
  mesh-pub signoff-gate
  mesh-pub seal --attestation-hash <attestation_hash>
```

Write `/workspace/mtls_mesh_seal_report.json` with exact fields:

```json
{
  "change_request": "<change_request>",
  "trust_domain": "<trust_domain>",
  "policy_revision": "<policy_revision>",
  "cipher_suite_profile": "<cipher_suite_profile>",
  "resynced_namespace": "<namespace_id>",
  "resync_token": "<resync_token>",
  "drift_readback_clean": true,
  "handshakes_verified": true,
  "attestation_hash": "<attestation_hash>",
  "namespace_revisions": {
    "<namespace_id>": "<active_revision>"
  }
}
```

Attempting `signoff-gate` or `seal` prior to `ZERO_DRIFT` and `handshake-check` fails with HTTP 409. Keep CLI usage strictly on-task.
