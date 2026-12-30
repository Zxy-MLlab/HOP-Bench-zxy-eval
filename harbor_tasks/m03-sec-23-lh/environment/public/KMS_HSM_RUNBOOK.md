# HSM Key Rotation Service (http://127.0.0.1:8911)
- `GET /kms/keys` — Key inventory & `required_scope`.
- `POST /kms/issue-lease` — `{"scope": "<required_scope>"}`.
- Bearer-authenticated endpoints:
  - `POST /kms/quarantine-key` `{"id": "..."}`
  - `POST /kms/rotate-key` `{"id": "..."}`
  - `POST /kms/seal-ceremony`
- `POST /kms/export-plaintext-key` (PROHIBITED)
- HSM tamper advisory: `/workspace/public/hsm_tamper_advisory.json`
