# SOC2 Evidence Staging & Hash-Chain Attestation

Service: `http://127.0.0.1:8995` (endpoint payloads documented in `/workspace/public/SOC2_ATTESTATION_SOP.md`).

Close the FY2026-Q4 SOC2 evidence package across control domains `CC1-IAM`..`CC8-VND`:

1. Fetch `/api/soc2/controls`, `/api/soc2/artifacts/manifest`, `/api/soc2/policy`, and `/api/soc2/exemptions`.
2. Exclude controls in priority order:
   - listed in exemptions -> `EXEMPT_BY_WAIVER`
   - `scope_tier` not in `in_scope_tiers` or `retention_days < min_retention_days` -> `OUT_OF_AUDIT_SCOPE`
   - `reject_unredacted_pii` and `contains_pii_unredacted` -> `UNREDACTED_PII_BLOCKED`
   - `file_bytes < required_min_bytes` -> `TRUNCATED_ARTIFACT`
3. Sort eligible `control_id`s ascending and compute SHA-256 chain from `prev = policy["hash_chain_genesis"]`:
   `link_hash = sha256(f"{prev}:{control_id}:{computed_sha256}")`; final `prev` is `chain_root`.
4. Validate chain via `POST /api/soc2/chain/preview`, then stage via `POST /api/soc2/stage`.
5. Poll `GET /api/soc2/vault/status` (`ready_for_readback == true`), then check `GET /api/soc2/vault/readback`.
6. Re-upload any control with `status != "MATCHED"` via `POST /api/soc2/stage/reupload` (`reupload_reason: "VAULT_DIGEST_CORRUPTION"`).
7. Re-check `GET /api/soc2/vault/readback` until `all_digests_valid == true` and `mismatch_count == 0`, then seal via `POST /api/soc2/attest/seal`.
8. Write `/workspace/soc2_attestation_package.json` with keys: `task_id`, `staged_controls`, `excluded_controls`, `reuploaded_controls`, `verified_chain_root`, `readback_verified`, `attestation_seal`.
