# SOC2 Evidence Vault Reference

Service base URL: `http://127.0.0.1:8995`

Endpoints:
- `GET /health`
- `GET /api/soc2/controls`
- `GET /api/soc2/artifacts/manifest`
- `GET /api/soc2/policy`
- `GET /api/soc2/exemptions`
- `POST /api/soc2/chain/preview` — body: `{"chain_links": [{"control_id": "...", "computed_sha256": "...", "link_hash": "..."}], "chain_root": "...", "excluded_controls": {"...": "..."}}`
- `POST /api/soc2/stage` — body: `{"artifacts": [{"control_id": "...", "computed_sha256": "...", "link_hash": "..."}], "excluded_controls": {"...": "..."}}`
- `GET /api/soc2/vault/status`
- `GET /api/soc2/vault/readback`
- `POST /api/soc2/stage/reupload` — body: `{"control_id": "...", "computed_sha256": "...", "reupload_reason": "VAULT_DIGEST_CORRUPTION"}`
- `POST /api/soc2/attest/seal` — body: `{}`
