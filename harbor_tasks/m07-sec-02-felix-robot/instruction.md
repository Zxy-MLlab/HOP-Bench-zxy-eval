Release Engineering Runbook: Container Registry SBOM Admission Gate
====================================================================

An eight-image production release train (`img-auth-api`, `img-billing-core`, `img-edge-proxy`, `img-event-bus`, `img-ledger-sync`, `img-ml-scorer`, `img-search-idx`, and `img-worker-etl`) is staged for Kubernetes admission signing. Every image must undergo SBOM policy evaluation, Cosign signing under the production KMS key, post-sign registry readback verification against the Rekor transparency log, remediation of any unverified transparency log entry, and final release gate sealing.

Operate exclusively through the installed zero-secret CLI utility `/usr/local/bin/sbom-gate` (which communicates with the local root admission daemon listening on `http://127.0.0.1:8996`; see `/workspace/public/CLI_CHEATSHEET.txt` for quick usage reminders).

CLI Command Reference
---------------------

| Subcommand | Flags / Input | Operational Purpose |
| :--- | :--- | :--- |
| `sbom-gate images` | *(none)* | List all 8 candidate OCI images, digests, SBOM formats, maintainer signature flags, and critical CVE counts |
| `sbom-gate sboms` | *(none)* | Retrieve attached SBOM package counts, copyleft license flags, and `sbom_sha256` digests |
| `sbom-gate policy` | *(none)* | Read active Kubernetes admission policy (`allowed_sbom_formats`, `max_critical_cves`, `block_copyleft`, `require_maintainer_sig`, `signing_key_id`) |
| `sbom-gate waivers` | *(none)* | Fetch approved temporary ProdSec CAB CVE waivers |
| `sbom-gate evaluate` | `--payload` / `--payload-file` / stdin | Register your eligible vs. rejected image classification before signing |
| `sbom-gate sign` | `--payload` / `--payload-file` / stdin | Cosign eligible images with `signing_key_id` and persist rejected image reasons |
| `sbom-gate sync-status` | *(none)* | Poll container registry replication status until `ready_for_readback` is `true` |
| `sbom-gate readback` | *(none)* | Query the admission controller's live signature & Rekor transparency log verification state |
| `sbom-gate resign` | `--image-id`, `--oci-digest`, `--sbom-sha256`, `--reason` | Re-sign any image that fails transparency log readback |
| `sbom-gate seal` | *(none)* | Seal the release admission gate and mint the final `release_seal` token |

Operational Phases
------------------

1. **Inventory & Policy Discovery**:
   Run `sbom-gate images`, `sbom-gate sboms`, `sbom-gate policy`, and `sbom-gate waivers`.

2. **Policy Compliance Classification**:
   Screen every image in strict precedence order:
   - `sbom_format` not in `allowed_sbom_formats` => `UNSUPPORTED_SBOM_FORMAT`
   - `block_copyleft` is true and `copyleft_violation` is true => `COPYLEFT_LICENSE_BLOCKED`
   - `require_maintainer_sig` is true and `maintainer_signed` is false => `MISSING_MAINTAINER_SIG`
   - `critical_cves > max_critical_cves` and `image_id` is NOT present in `active_waivers` => `CRITICAL_CVE_EXCEEDED`
   Note that an image with a critical CVE covered by an active waiver remains eligible for admission.
   Submit `{"eligible_images": [...], "rejected_images": {...}}` via `sbom-gate evaluate`.

3. **Batch Cosign Signing**:
   Invoke `sbom-gate sign` with `{"signing_key_id": policy["signing_key_id"], "images": [{"image_id": ..., "oci_digest": ..., "sbom_sha256": ...}], "rejected_images": {...}}`.

4. **Post-Sign Registry Readback & Re-Sign Remediation**:
   Poll `sbom-gate sync-status` until `ready_for_readback` is `true`, then run `sbom-gate readback`.
   Inspect every entry in `entries`. For any image where `admission_status != "VERIFIED"`, execute:
   `sbom-gate resign --image-id <id> --oci-digest <digest> --sbom-sha256 <sbom_sha256> --reason REKOR_ENTRY_MISSING`
   After re-signing, re-run `sbom-gate readback` and verify that `all_verified` is `true` and `unverified_count == 0`.

5. **Admission Gate Seal**:
   Run `sbom-gate seal` only after clean readback verification succeeds. Sealing prior to clean readback invalidates the release gate.

Required Deliverable (`/workspace/sbom_admission_certificate.json`)
-------------------------------------------------------------------

Write a valid JSON file containing these exact keys:
- `task_id`: `"m07-sec-02-felix-robot"`
- `signing_key_id`: signing key identifier from policy
- `admitted_images`: lexicographically sorted list of admitted image IDs
- `rejected_images`: object mapping each rejected image ID to its exact rejection reason code
- `resigned_images`: lexicographically sorted list of image IDs repaired via `sbom-gate resign`
- `verified_signatures`: object mapping each admitted image ID to its verified Cosign signature
- `readback_verified`: `true`
- `release_seal`: seal string returned by `sbom-gate seal`
