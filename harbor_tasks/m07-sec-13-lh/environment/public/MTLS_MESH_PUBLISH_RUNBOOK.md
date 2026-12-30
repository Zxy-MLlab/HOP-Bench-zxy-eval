# Zero-Trust mTLS Mesh Policy Publish Runbook (CHG-MESH-2026-4418)

Operational standard for publishing strict mTLS peer-authentication policies across the eight production service-mesh namespaces using `/usr/local/bin/mesh-pub`.

## Required Publish Sequence

1. **Discovery & Trust Validation**
   - Retrieve the publish charter (`mesh-pub charter`), namespace inventory (`mesh-pub namespaces`), and signed policy bundle (`mesh-pub policy-bundle`).
   - Validate SPIFFE trust-domain alignment and bundle integrity (`mesh-pub validate-trust`).
2. **Plan Compilation & Bulk Apply**
   - Compile the 8-namespace publish plan (`mesh-pub compile-plan`) and push the strict policy revision (`mesh-pub apply`).
3. **Post-Publish Drift Readback & Remediation**
   - Execute `mesh-pub drift-readback` immediately after apply. Control-plane xDS ACKs can stall on individual clusters; any drifted namespace will remain on the legacy permissive revision.
   - Pull sidecar diagnostics (`mesh-pub sidecar-diag --ns <namespace>`) to obtain the authorized resync token, then run `mesh-pub resync`.
   - Re-run `mesh-pub drift-readback` to confirm `ZERO_DRIFT`.
4. **Handshake Verification, Signoff Gate & Seal**
   - Run cross-namespace mTLS handshake probes (`mesh-pub handshake-check`).
   - Evaluate `mesh-pub signoff-gate` to compute the canonical attestation hash.
   - Seal the rollout (`mesh-pub seal --attestation-hash <hash>`) and write `/workspace/mtls_mesh_seal_report.json`.
