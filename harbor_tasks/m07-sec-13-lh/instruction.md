# Mesh policy cutover for CHG-MESH-2026-4418

Complete one rollout in the local, synthetic mesh using `/usr/local/bin/mesh-pub`. The procedure and CLI contract are in `/workspace/public/MTLS_MESH_PUBLISH_RUNBOOK.md`.

Before sealing, establish that **every namespace** in the original inventory is serving the approved policy revision in strict mode and that the cross-namespace handshake check passed. A successful write acknowledges only the requested change. Other sidecars may report delayed updates during the rollout. Reconcile only observed differences and keep every distinct full readback. The continuity desk requires a signed impact journal that preserves prior workload reservations across postings, including the final release. Follow the allocation contract in the runbook. Signing fixes the journal permanently. An accepted seal confirms receipt only.

Write `/workspace/mtls_mesh_seal_report.json` as a JSON object with exactly these fields.

- `change_request`, `trust_domain`, `policy_revision`, `cipher_suite_profile` from the approved change.
- `resynced_namespaces`, the sorted list of namespaces actually repaired, empty if none.
- `drift_readback_clean` and `handshakes_verified`, JSON booleans.
- `namespace_revisions`, a mapping of all namespace IDs to their final active revisions.
- `impact_journal`, exactly the array filed at sealing.
- `attestation_hash`, the value accepted by the seal.

Use only the local simulation. Keep diagnostic references out of the report.
